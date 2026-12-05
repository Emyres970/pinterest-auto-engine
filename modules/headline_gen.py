"""
Pinterest headline generation: research-led, three-stage editorial system.

Stage 1: Read and understand the complete article.
Stage 2: Generate distinct Pinterest headline angles.
Stage 3: Independently evaluate and approve the exact wording.

Provider & Model order (Quality-Boosted Hybrid):
- Stage 1 (Analysis)   : gemini-3.5-flash-lite -> gemini-3.1-flash-lite
- Stage 2 (Generation) : gemini-3.5-flash-lite -> gemini-3.1-flash-lite
- Stage 3 (Evaluation) : gemini-4-hydrogen -> gemini-3.1-flash-lite -> gemini-3.5-flash-lite
- Final fallback       : Cerebras / gpt-oss-120b (if CEREBRAS_API_KEY is configured)

The public generate_headline() interface and return keys remain compatible
with main.py.
"""

import difflib
import json
import logging
import os
import re
import string
import time

log = logging.getLogger(__name__)

GEMINI_STAGE_MODELS = {
    "analysis": ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite"),
    "generation": ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite"),
    "evaluation": (
        "gemini-4-hydrogen",
        "gemini-3.1-flash-lite",
        "gemini-3.5-flash-lite",
    ),
}

# Minimum spacing per model to stay safely below RPM limits
# (5 RPM -> 12.5s minimum spacing; 15 RPM -> 4.2s minimum spacing)
MODEL_MIN_INTERVAL_SECONDS = {
    "gemini-4-hydrogen": 12.5,
    "gemini-3.5-flash-lite": 4.2,
    "gemini-3.1-flash-lite": 4.2,
}

CEREBRAS_MODEL = "gpt-oss-120b"

# Process-lifetime circuit breaker: once a Gemini model hits a quota/429
# error in this run, skip it cleanly instead of hammering rate limits.
EXHAUSTED_GEMINI_MODELS: set[str] = set()
_LAST_MODEL_CALL_AT: dict[str, float] = {}

NUMBER_WORDS = (
    "one", "two", "three", "four", "five", "six",
    "seven", "eight", "nine", "ten", "eleven", "twelve",
)

NUMBER_PATTERN = re.compile(
    r"^\s*(?:\d{1,2}|" + "|".join(NUMBER_WORDS) + r")\b",
    re.IGNORECASE,
)

RESEARCH_ANCHORS = [
    "Men Are Always Afraid To Lose This Kind Of Woman",
    "7 Things Parents Should Never Do In Front Of Their Children",
    "9 Things Cheaters Always Do On Their Phones",
    "5 Things Selfish Wives Do Every Day",
    "8 Hurtful Things Husbands Say That Wives Never Forget",
    "8 Signs Your Husband Enjoys Hurting You",
    "7 Signs You're In A Parenting Marriage Without Even Realizing It",
    "The Dark Side Of Marriage No One Talks About",
    "6 Harsh Truths About Marriage",
    "When A Man Hates His Wife, He Says These 7 Things",
    "When A Woman Is Cheating On Her Husband, She'll Slip Up In These 6 Ways",
    "When A Man Is Done With The Marriage, He Does These 5 Things Silently",
    "If You Notice These 5 Things In Your Husband, You're Emotionally Intelligent",
    "7 Ways Women Hurt Men Without Realizing How Deeply It Cut",
    "How To Silence A Narcissist With Just One Text",
    "Narcissistic Husbands Share One Pattern, And It's Terrifying",
    "If A Narcissist Is Cheating On You, These 14 Lines Will Always Show Up",
    "Understand The System: Why A Narcissist Can't Tolerate These 7 Aspects Of You",
]

FAMILIES = """
1. BEHAVIOURAL WARNING / INVENTORY
   "[Number] Things [Person] Do [Situation/Context]"
   "[Number] Things [Person] Say That [Consequence]"
   Use for recognisable actions, statements, habits, tactics and patterns.

2. HIDDEN-SIGN INTERPRETATION
   "[Number] Signs [Person/Relationship] [Hidden Reality]"
   Use when the article supports recognition of an underlying reality.
   Do not diagnose from one isolated behaviour.

3. WHEN — OPEN-LOOP CONDITIONAL REVELATION
   Family ID: when_conditional_revelation

   Core open-loop structures:
   - "When [Condition/Situation], [Person] [Does/Reacts/Slips Up] In These [N] Ways"
   - "When [Condition/Situation], [Person] Says These [N] Things"
   - "When [Condition/Situation], Watch For These [N] [Signs/Shifts/Red Flags]"
   - "When [Condition/Situation], These [N] Things Happen Next"
   - "When [Condition/Situation], Avoid Making These [N] Mistakes"

   CRITICAL: WHEN must ALWAYS leave an open loop that points forward to an
   unrevealed set ("These [N] ...") waiting inside the article. It must NEVER
   deliver a standalone quote, verdict, poetic contrast, or complete summary
   on the pin.

   Editorial test: Does the reader already know the takeaway from the pin
   alone, or must they click the article to uncover the [N] specific items?

4. IF — OPEN-LOOP CONDITIONAL DISCOVERY
   Family ID: if_conditional_discovery

   Core open-loop structures:
   - "If You Notice These [N] [Things/Signs/Habits] In [Person], [Meaningful Realization/Outcome]"
   - "If [Person] Does These [N] Things, [Hidden Reality / Warning]"
   - "If You're [Condition/Boundary], Watch Out For These [N] [Reactions/Tactics]"
   - "If You Want [Outcome] After [Condition], Start With These [N] [Steps/Shifts]"
   - "If [Condition], Here Are [N] Things [Person] Won't Tell You"

   CRITICAL: IF must ALWAYS point forward to an unrevealed set ("These [N] ..."
   or "Here Are [N] ...") inside the article so the reader must click to get
   the specifics. Never write a standalone aphorism or self-contained insight.

   Editorial test: Does the headline require a click to uncover the [N]
   specific items, signs, steps or truths?

5. UNCOMFORTABLE TRUTH
   "The Dark Side Of [Familiar Subject] No One Talks About."
   "The Hidden Cost Of [Familiar Situation]."
   "What [Accepted Idea] Leaves Out About [Subject]."
   Use for a genuine overlooked cost, contradiction or uncomfortable reality.

6. HARSH TRUTHS
   "[Number] Harsh/Uncomfortable Truths About [Specific Subject]."
   Use only when the article contains several distinct, challenging insights.

7. UNEXPECTED REVERSAL
   "[Number] Ways [Person] [Behaviour] Without Realising [Consequence]."
   Use when the article changes how a familiar experience should be understood.

8. RELATIONSHIP CONSEQUENCES / CAUSE AND EFFECT
   "[Number] [Behaviours/Patterns] That Lead To [Specific Consequence]."
   "[Number] Things [Person] Does That Slowly [Specific Consequence]."

9. DIRECT INSTRUCTION / DISCOVERY
   "If [Specific Problem], Start With These [N] [Actions/Shifts]."
   "If [Person] [Behaviour], Avoid These [N] Mistakes."
   "[Specific Situation] — Here Are [N] Reasons Why It Happens / What It Means."
   Promise an action only when the article actually gives useful advice.

WHEN and IF are open-loop CTR frames, never closed-loop quote cards.
Every WHEN or IF headline must open a curiosity gap that points forward to
an unrevealed set inside the article.
"""

EDITORIAL_DNA = """
The target blogger's headline instincts are:

- Start with a recognisable person, relationship, behaviour or situation.
- Make the reader understand the subject immediately.
- Promise a concrete inventory, sign, explanation, consequence or discovery
  waiting inside the article.
- OPEN-LOOP CTR RULE: The goal is blog click-throughs, NOT quote-card saves.
  Never resolve the insight or deliver the punchline on the pin.
- Point forward with unresolved hooks ("These 6 Ways", "These 5 Things",
  "These 7 Signs", "These 5 Mistakes") so readers must click to discover the
  details.
- Create curiosity through an unresolved gap, not a finished quote.
- Use direct, plain language with a strong reader-facing angle.
- Prefer specific relationship nouns and verbs over abstract emotional language.
- Make the headline feel like a clickable discovery, never a standalone essay
  quote or affirmation.
- Numbered packaging is the default when the article supports a real count.
- A strong headline can be uncomfortable, but it must remain accurate.
- Do not copy the research examples. Reproduce their editorial instincts.

The headline should make a reader think:
"I recognise this situation. I want to know which behaviours, signs,
truths or consequences the article explains."
"""

ANALYSIS_SYSTEM_PROMPT = """
You are an exacting editorial analyst. Read the complete article and identify
what it actually says before anyone writes a headline.

Do not write headlines in this stage. Do not turn the article into generic
self-help advice. Do not mistake one memorable sentence for the central point.

Identify:
- The actual subject and central argument.
- The reader and concrete problem.
- The main tension or contradiction.
- Distinct supporting points.
- Observable behaviours, statements and situations.
- Consequences described by the article.
- Surprising but supported interpretations.
- Practical actions, only if actually recommended.
- The strongest concrete reader-facing angles.
- Unsupported claims, promises and exaggerations to avoid.
- Countable groups that could honestly support numbered headlines.
- Short exact evidence excerpts supporting the most useful points.

Separate explicit claims from reasonable inferences. Never invent examples,
numbers, signs, diagnoses, advice or claims.

A numbered headline is appropriate only if the article contains enough
genuinely distinct material. State the countable material and the maximum
honest count where possible.

Return only valid JSON:
{
  "central_subject": "",
  "central_argument": "",
  "target_reader": "",
  "reader_problem": "",
  "main_tension": "",
  "key_points": [],
  "observable_behaviours": [],
  "consequences": [],
  "surprising_insights": [],
  "practical_actions": [],
  "strongest_headline_angles": [],
  "unsupported_claims_to_avoid": [],
  "usable_numbered_material": [],
  "evidence_excerpts": [],
  "article_type": "",
  "numbered_headline_supported": true,
  "maximum_honest_count": 0
}
"""

GENERATION_SYSTEM_PROMPT = f"""
You are a senior Pinterest editorial strategist. Your task is to package
articles using a specific blogger's researched headline instincts, not to
invent a new style.

{EDITORIAL_DNA}

THE RESEARCHED HEADLINE FAMILIES:
{FAMILIES}

RESEARCH ANCHORS — STUDY THE MECHANICS, DO NOT COPY THE WORDING:
{json.dumps(RESEARCH_ANCHORS, ensure_ascii=False)}

HOW TO THINK:
1. Identify the strongest reader-facing subject or situation.
2. Identify the most concrete article-supported material.
3. Choose the formula family that makes that material most compelling.
4. Choose a curiosity mechanism: recognition, interpretation, discovery,
   consequence or uncomfortable truth.
5. Make the promise specific enough to understand without reading the article.
6. Create genuinely different editorial entry points, not cosmetic rewrites.

NUMBERED HEADLINES:
Aim for approximately 90% numbered candidates when the article supports
genuinely countable material. For ten candidates, aim for nine numbered
candidates when the evidence supports that many. This is a target for the
candidate mix, not permission to invent lists or inflate counts.

CANDIDATE DIVERSITY & OPEN-LOOP REQUIREMENT FOR WHEN & IF:
Generate ten distinct candidates. Give WHEN and IF deliberate attention:
- Aim to include two WHEN candidates when distinct open-loop angles are
  supported.
- Aim to include two IF candidates when distinct open-loop angles are
  supported.
- Every WHEN and IF candidate MUST leave an unresolved information gap using
  a forward pointer such as "These [N] Ways", "These [N] Things",
  "These [N] Signs", "These [N] Phrases", "These [N] Mistakes", or
  "These [N] Shifts" that requires clicking the article to uncover.
- Do not force either family if the article offers no truthful, countable
  open-loop angle.

Use remaining slots for distinct actions, statements, hidden signs,
consequences, uncomfortable truths, reversals and useful discoveries.
Do not generate ten versions of the same promise.

REJECT THESE STYLES:
- Closed-loop quote cards, poetic contrasts, or complete verdicts that give
  away the takeaway on the pin (such as "It's Not Grace—It's Control",
  "It Feels Rude Before It Feels Sacred", or "X Isn't Y—It's Z").
- Any WHEN or IF headline that resolves itself on the pin without pointing
  forward to an unrevealed set ("These [N] ...").
- Essay excerpts and poetic observations.
- Inspirational or therapy-sounding affirmations.
- Vague emotional fragments.
- Abstract metaphors that conceal the subject.
- Dramatic quote-like statements.
- Generic claims about healing, worth, pain or growth.
- Constructions such as "doesn't just hurt you, it steals...",
  "you were never broken", "it was never about...", or "the truth is...".
- Headlines that repeat the article title without adding a reader-facing angle.
- Unsupported absolutes such as always, never and every.
- Claims that make one behaviour sound universal.

SUBJECT CLARITY:
Name the person, relationship, behaviour or situation clearly. "Narcissist"
is useful only when the article supports that subject.

OUTPUT:
Return exactly ten candidates if possible. Each candidate must include:
family, headline, angle, curiosity_mechanism, and generation_score.
Use the exact family IDs "when_conditional_revelation" and
"if_conditional_discovery".

Return only valid JSON:
{{
  "candidates": [
    {{
      "family": "when_conditional_revelation",
      "headline": "Complete headline",
      "angle": "Distinct article-supported angle",
      "curiosity_mechanism": "recognition",
      "generation_score": 8
    }}
  ],
  "blue_words": [],
  "emotion": "",
  "editorial_angle": ""
}}
"""

EVALUATION_SYSTEM_PROMPT = f"""
You are an independent, demanding Pinterest headline editor. You are not
the generator. Do not rewrite candidate wording.

{EDITORIAL_DNA}

RESEARCHED FAMILIES:
{FAMILIES}

OPEN-LOOP CTR TEST (CRITICAL):
If a reader sees ONLY this pin on Pinterest, do they already know the
takeaway, or must they click the article to uncover the specific items?
- REJECT (approved: false, curiosity <= 4) any headline that acts as a
  self-contained quote card, moral, or contrast punchline (e.g.
  "It's Not X—It's Y", "It Feels X Before It Feels Y").

WHEN TEST:
A WHEN headline must connect a real situation, condition or event to an
unrevealed set waiting inside the article ("These [N] Ways", "These [N] Things",
"These [N] Signs", "These [N] Mistakes", etc.). REJECT any WHEN headline that
does not point forward to an unrevealed set or that finishes the thought on
the pin.

IF TEST:
An IF headline must connect a real condition to an unrevealed set or
forward-pointing discovery waiting inside the article ("If You Notice These
[N] Things...", "If [Person] Does These [N] Things...", "If You Want [X],
Start With These [N]..."). REJECT any IF headline that delivers a standalone
aphorism without pointing forward to unrevealed items.

SCORE EACH DIMENSION FROM 1 TO 10:
1. article_fidelity
2. formula_fit
3. subject_clarity
4. specificity
5. curiosity
6. pinterest_readability
7. distinctiveness

Reject closed-loop quote cards, poetic contrasts, vague, generic,
essay-like, slogan-like, awkward, unsupported or misleading headlines.

A candidate should normally be approved only when:
- article_fidelity is at least 8;
- subject_clarity is at least 7;
- specificity is at least 7;
- curiosity is at least 8;
- pinterest_readability is at least 7;
- overall score is at least 8.

Do not approve all candidates to be agreeable. Be selective.

Return only valid JSON:
{{
  "evaluations": [
    {{
      "headline": "Exact original candidate wording",
      "approved": true,
      "score": 8.5,
      "dimensions": {{
        "article_fidelity": 9,
        "formula_fit": 8,
        "subject_clarity": 9,
        "specificity": 8,
        "curiosity": 8,
        "pinterest_readability": 9,
        "distinctiveness": 8
      }},
      "reason": "Brief, specific editorial explanation"
    }}
  ]
}}
"""

# Retain the historical prompt name for any existing imports or integrations.
SYSTEM_PROMPT = "\n\n".join((
    ANALYSIS_SYSTEM_PROMPT,
    GENERATION_SYSTEM_PROMPT,
    EVALUATION_SYSTEM_PROMPT,
))


# ---------------------------------------------------------------------------
# JSON AND TEXT HELPERS
# ---------------------------------------------------------------------------

def _parse_response(response_text: str) -> dict:
    raw = (response_text or "").strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
    raw = re.sub(r"\s*```$", "", raw)
    start, end = raw.find("{"), raw.rfind("}")
    if start >= 0 and end > start:
        raw = raw[start:end + 1]

    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("Model response must be a JSON object.")
    return parsed


def _normalise_headline(headline: str) -> str:
    value = (headline or "").casefold()
    value = value.translate(
        str.maketrans("", "", string.punctuation + "“”‘’—–")
    )
    return " ".join(value.split())


def _similarity(left: str, right: str) -> float:
    return difflib.SequenceMatcher(
        None, _normalise_headline(left), _normalise_headline(right)
    ).ratio()


def _is_numbered_headline(headline: str) -> bool:
    return bool(NUMBER_PATTERN.match((headline or "").strip()))


def _is_quote_like_or_slogan(headline: str) -> bool:
    text = " ".join((headline or "").casefold().split())
    patterns = (
        r"\bdoesn't just\b",
        r"\bdoes not just\b",
        r"\bwasn't just\b",
        r"\bwas not just\b",
        r"\byou were never broken\b",
        r"\byou are not broken\b",
        r"\bit was never about\b",
        r"\bit's not about\b",
        r"\bit is not about\b",
        r"\bthe truth is\b",
        r"\b(?:it's|it is|that's|that is)\s+not\b[^.?!]{1,60}[—–,-]\s*(?:it's|it is|that's|that is)\b",
        r"\bnot\s+[a-z][a-z\s'-]{1,30}[—–]\s*(?:it's|it is|that's|that is)\b",
        r"\bbefore it feels\b",
        r"\buntil it feels\b",
        r"\b(?:isn't|is not|wasn't|was not)\s+[a-z][a-z\s'-]{1,30}[—–,;]\s*(?:it's|it is)\b",
    )
    return any(re.search(pattern, text) for pattern in patterns)


def _is_closed_loop_conditional(headline: str, family: str = "") -> bool:
    text = " ".join((headline or "").split())
    is_conditional = (
        family in ("when_conditional_revelation", "if_conditional_discovery")
        or bool(re.match(r"^(?:when|if)\b", text, re.IGNORECASE))
    )
    if not is_conditional:
        return False

    number_alt = "|".join(NUMBER_WORDS)
    has_open_loop_pointer = (
        bool(
            re.search(
                rf"\b(?:these|those|the)\s+(?:\d{{1,2}}|{number_alt})\b",
                text,
                re.IGNORECASE,
            )
        )
        or bool(
            re.search(
                rf"\b(?:\d{{1,2}}|{number_alt})\s+"
                r"(?:things|ways|signs|phrases|mistakes|shifts|clues|habits|"
                r"tactics|reasons|steps|truths|rules|patterns|lies|"
                r"behaviours|behaviors|lines|aspects|words)\b",
                text,
                re.IGNORECASE,
            )
        )
        or bool(
            re.search(
                r"\b(?:this one|here are|here's why|here is why|"
                r"here's what|here is what|what happens next)\b",
                text,
                re.IGNORECASE,
            )
        )
    )
    return not has_open_loop_pointer


def _compact_analysis(analysis: dict) -> dict:
    limits = {
        "central_subject": 350,
        "central_argument": 650,
        "target_reader": 300,
        "reader_problem": 450,
        "main_tension": 450,
        "article_type": 120,
    }

    packet = {}
    for key, limit in limits.items():
        packet[key] = str(analysis.get(key, "") or "")[:limit]

    list_limits = {
        "key_points": (8, 190),
        "observable_behaviours": (8, 180),
        "consequences": (6, 180),
        "surprising_insights": (5, 180),
        "practical_actions": (5, 150),
        "strongest_headline_angles": (6, 180),
        "unsupported_claims_to_avoid": (6, 150),
        "usable_numbered_material": (6, 180),
        "evidence_excerpts": (5, 190),
    }

    for key, (count, length) in list_limits.items():
        values = analysis.get(key, [])
        if not isinstance(values, list):
            values = []

        packet[key] = [
            str(value).strip()[:length]
            for value in values[:count]
            if str(value).strip()
        ]

    packet["numbered_headline_supported"] = bool(
        analysis.get("numbered_headline_supported", False)
    )

    try:
        packet["maximum_honest_count"] = max(
            0, min(20, int(analysis.get("maximum_honest_count", 0)))
        )
    except (TypeError, ValueError):
        packet["maximum_honest_count"] = 0

    return packet


# ---------------------------------------------------------------------------
# PROVIDER RESPONSE VALIDATION
# ---------------------------------------------------------------------------

def _validate_stage_response(data: dict, stage: str) -> dict:
    """Reject valid JSON that does not contain the required stage output."""

    if not isinstance(data, dict):
        raise ValueError(f"{stage} response must be a JSON object.")

    if stage == "analysis":
        if not str(data.get("central_subject", "")).strip():
            raise ValueError(
                "Analysis response is missing central_subject."
            )
        if not str(data.get("central_argument", "")).strip():
            raise ValueError(
                "Analysis response is missing central_argument."
            )

    elif stage == "generation":
        candidates = data.get("candidates")
        if not isinstance(candidates, list):
            raise ValueError(
                "Generation response is missing the candidates list."
            )

        valid_candidates = [
            item for item in candidates
            if isinstance(item, dict)
            and str(item.get("headline", "")).strip()
        ]

        if not valid_candidates:
            raise ValueError(
                "Generation response contains no usable headline candidates."
            )

    elif stage == "evaluation":
        evaluations = data.get("evaluations")
        if not isinstance(evaluations, list) or not evaluations:
            raise ValueError(
                "Evaluation response contains no evaluations."
            )

        valid_evaluations = [
            item for item in evaluations
            if isinstance(item, dict)
            and str(item.get("headline", "")).strip()
        ]

        if not valid_evaluations:
            raise ValueError(
                "Evaluation response contains no usable evaluation entries."
            )

    return data


# ---------------------------------------------------------------------------
# PROVIDER HELPERS
# ---------------------------------------------------------------------------

def _combined_prompt(system_prompt: str, prompt: str) -> str:
    return (
        system_prompt.strip()
        + "\n\n"
        + "=" * 60
        + "\nTASK\n"
        + "=" * 60
        + "\n"
        + prompt.strip()
    )


def _log_usage(provider: str, response) -> None:
    usage = getattr(response, "usage", None)
    if usage:
        log.info(
            "  %s usage: prompt=%s completion=%s total=%s tokens",
            provider,
            getattr(usage, "prompt_tokens", "?"),
            getattr(usage, "completion_tokens", "?"),
            getattr(usage, "total_tokens", "?"),
        )
        return

    meta = getattr(response, "usage_metadata", None)
    if meta:
        log.info(
            "  %s usage: prompt=%s completion=%s total=%s tokens",
            provider,
            getattr(meta, "prompt_token_count", "?"),
            getattr(meta, "candidates_token_count", "?"),
            getattr(meta, "total_token_count", "?"),
        )


def _pace_gemini_model(model: str) -> None:
    min_interval = MODEL_MIN_INTERVAL_SECONDS.get(model, 4.2)
    last_call = _LAST_MODEL_CALL_AT.get(model)
    if last_call is not None:
        elapsed = time.monotonic() - last_call
        if elapsed < min_interval:
            wait_s = min_interval - elapsed
            log.info("  RPM pacing [%s]: sleeping %.1fs", model, wait_s)
            time.sleep(wait_s)
    _LAST_MODEL_CALL_AT[model] = time.monotonic()


def _is_gemini_quota_error(exc: Exception) -> bool:
    error_text = str(exc).casefold()
    return any(
        marker in error_text
        for marker in (
            "429",
            "resource_exhausted",
            "quota",
            "rate limit",
        )
    )


def _try_gemini(
    model: str,
    prompt: str,
    system_prompt: str,
    temperature: float = 0.7,
    stage: str = "unspecified",
) -> dict:
    from google import genai
    from google.genai import types

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not configured.")

    client = genai.Client(api_key=api_key)

    config_kwargs = {
        "system_instruction": system_prompt.strip(),
        "response_mime_type": "application/json",
    }
    if not model.startswith("gemini-4"):
        config_kwargs["temperature"] = temperature

    _pace_gemini_model(model)

    response = client.models.generate_content(
        model=model,
        contents=prompt.strip(),
        config=types.GenerateContentConfig(**config_kwargs),
    )
    _log_usage(f"Gemini/{model}", response)

    content = getattr(response, "text", None)
    if not content:
        raise ValueError(f"Gemini/{model} returned an empty response.")

    parsed = _parse_response(content)
    return _validate_stage_response(parsed, stage)


def _try_cerebras(
    prompt: str,
    system_prompt: str,
    temperature: float = 0.7,
    max_completion_tokens: int = 4096,
    stage: str = "unspecified",
) -> dict:
    """
    Call Cerebras once, then make one focused recovery request only when
    its response is empty, malformed JSON, or structurally invalid.
    """

    from cerebras.cloud.sdk import Cerebras

    api_key = os.getenv("CEREBRAS_API_KEY")
    if not api_key:
        raise RuntimeError("CEREBRAS_API_KEY is not configured.")

    client = Cerebras(
        api_key=api_key,
        max_retries=0,
    )

    combined = _combined_prompt(system_prompt, prompt)

    request_args = {
        "model": CEREBRAS_MODEL,
        "messages": [{
            "role": "user",
            "content": combined,
        }],
        "temperature": temperature,
        "max_completion_tokens": max_completion_tokens,
        "response_format": {"type": "json_object"},
    }

    response = client.chat.completions.create(**request_args)
    _log_usage("Cerebras", response)

    content = response.choices[0].message.content

    try:
        if not content:
            raise ValueError("Cerebras returned an empty response.")

        parsed = _parse_response(content)
        return _validate_stage_response(parsed, stage)

    except (ValueError, json.JSONDecodeError) as first_error:
        first_error_message = str(first_error)
        log.warning(
            "  Cerebras returned an unusable %s response: %s",
            stage,
            first_error_message,
        )

    recovery_prompt = (
        prompt.strip()
        + "\n\n"
        + "RECOVERY INSTRUCTION:\n"
        + f"Your previous response for the {stage} stage was unusable: "
        + first_error_message[:500]
        + "\nReturn a complete, corrected JSON object now. "
        + "Do not return commentary, markdown fences, or an explanation. "
        + "Include every required field and the required non-empty stage "
        + "content. Preserve the original task and evidence."
    )

    retry_args = dict(request_args)
    retry_args["messages"] = [{
        "role": "user",
        "content": _combined_prompt(system_prompt, recovery_prompt),
    }]
    retry_args["temperature"] = min(float(temperature), 0.2)

    log.warning(
        "  Cerebras: making one structured-response recovery attempt "
        "for the %s stage.",
        stage,
    )

    retry_response = client.chat.completions.create(**retry_args)
    _log_usage("Cerebras retry", retry_response)

    retry_content = retry_response.choices[0].message.content

    try:
        if not retry_content:
            raise ValueError("Cerebras recovery response was empty.")

        parsed = _parse_response(retry_content)
        return _validate_stage_response(parsed, stage)

    except (ValueError, json.JSONDecodeError) as retry_error:
        raise RuntimeError(
            f"Cerebras could not produce a valid {stage} response "
            f"after one recovery attempt. "
            f"First response: {first_error_message}. "
            f"Recovery response: {retry_error}"
        ) from retry_error


def _call_model(
    system_prompt: str,
    prompt: str,
    temperature: float = 0.7,
    max_completion_tokens: int = 4096,
    stage: str = "unspecified",
) -> dict:
    """
    Quality-Boosted Hybrid routing:
    - Stages 1 & 2: gemini-3.5-flash-lite -> gemini-3.1-flash-lite
    - Stage 3     : gemini-4-hydrogen -> gemini-3.1-flash-lite -> gemini-3.5-flash-lite
    - Fallback    : Cerebras (if CEREBRAS_API_KEY is configured)
    """

    gemini_key = os.getenv("GEMINI_API_KEY")
    cerebras_key = os.getenv("CEREBRAS_API_KEY")
    errors = []

    if gemini_key:
        models = GEMINI_STAGE_MODELS.get(
            stage,
            ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite"),
        )

        for model in models:
            if model in EXHAUSTED_GEMINI_MODELS:
                log.info(
                    "  AI provider [%s]: skipping %s (exhausted earlier in this run).",
                    stage,
                    model,
                )
                continue

            log.info("  AI provider [%s]: Gemini / %s", stage, model)

            try:
                return _try_gemini(
                    model=model,
                    prompt=prompt,
                    system_prompt=system_prompt,
                    temperature=temperature,
                    stage=stage,
                )
            except Exception as exc:
                errors.append(f"{model}: {exc}")
                if _is_gemini_quota_error(exc):
                    EXHAUSTED_GEMINI_MODELS.add(model)
                    log.warning(
                        "  Gemini model %s hit quota/rate limit during %s; "
                        "circuit-breaking it for the rest of this run.",
                        model,
                        stage,
                    )
                else:
                    log.warning(
                        "  Gemini model %s failed during %s: %s",
                        model,
                        stage,
                        exc,
                    )

    if cerebras_key:
        log.info(
            "  AI fallback [%s]: Cerebras / %s",
            stage,
            CEREBRAS_MODEL,
        )
        try:
            return _try_cerebras(
                prompt,
                system_prompt,
                temperature,
                max_completion_tokens,
                stage=stage,
            )
        except Exception as cerebras_error:
            errors.append(f"Cerebras: {cerebras_error}")

    if not gemini_key and not cerebras_key:
        raise RuntimeError(
            "No usable AI provider is configured. Add GEMINI_API_KEY "
            "(or CEREBRAS_API_KEY) to GitHub Actions secrets."
        )

    raise RuntimeError(
        f"All configured AI models failed during {stage}. "
        + " | ".join(errors)
    )


# ---------------------------------------------------------------------------
# STAGE 1: COMPLETE ARTICLE ANALYSIS
# ---------------------------------------------------------------------------

def _build_analysis_prompt(title: str, body: str) -> str:
    return f"""
ARTICLE TITLE:
{title}

COMPLETE ARTICLE BODY:
{body}

Read the complete article. Do not generate headlines.
Identify its real argument, evidence, concrete reader-facing angles,
unsupported claims and any genuinely countable material.

Include short exact evidence excerpts that support your analysis.
Return the JSON structure specified in your instructions.
"""


def _analyse_article(title: str, body: str) -> dict:
    if not body or not body.strip():
        raise ValueError("Cannot analyse an empty article body.")

    result = _call_model(
        ANALYSIS_SYSTEM_PROMPT,
        _build_analysis_prompt(title, body),
        temperature=0.2,
        max_completion_tokens=3072,
        stage="analysis",
    )

    if not result.get("central_subject"):
        raise ValueError(
            "Article analysis did not identify a central subject."
        )

    if not result.get("central_argument"):
        raise ValueError(
            "Article analysis did not identify its central argument."
        )

    return _compact_analysis(result)


# ---------------------------------------------------------------------------
# STAGES 2 AND 3: EVIDENCE-PACKET PROMPTS
# ---------------------------------------------------------------------------

def _build_headline_prompt(
    title: str,
    body: str,
    analysis: dict,
    recent_headlines: list[str],
) -> str:
    del body

    return f"""
ARTICLE TITLE:
{title}

ARTICLE EVIDENCE PACKET:
{json.dumps(analysis, ensure_ascii=False, separators=(",", ":"))}

PREVIOUS HEADLINES FOR THIS ARTICLE:
{json.dumps(recent_headlines, ensure_ascii=False, separators=(",", ":"))}

Generate ten distinct open-loop Pinterest CTR headlines. Aim to include
two WHEN and two IF candidates when distinct, truthful open-loop angles are
supported; use one if only one strong angle fits, and never force either family.

For EVERY WHEN or IF headline, point forward to an unrevealed set
("These [N] Ways", "These [N] Things", "These [N] Signs", "These [N] Phrases",
"These [N] Mistakes", or "These [N] Shifts") waiting inside the article so the
reader must click to discover the details. Never write standalone quote-card
verdicts or poetic contrasts (e.g. "It's Not X—It's Y" or "It Feels X Before
It Feels Y").

Aim for nine numbered candidates only when the article supports honest counts.
Use all researched families where they fit. Do not copy examples or invent
evidence, numbers, signs, behaviours, consequences or advice. Avoid title
repetition, previous headlines and poetic or reflective essay sentences.

Return the required JSON.
"""


def _build_evaluation_prompt(
    title: str,
    body: str,
    analysis: dict,
    candidates: list[dict],
    recent_headlines: list[str],
) -> str:
    del body

    return f"""
ARTICLE TITLE:
{title}

ARTICLE EVIDENCE PACKET:
{json.dumps(analysis, ensure_ascii=False, separators=(",", ":"))}

CANDIDATES TO EVALUATE:
{json.dumps(candidates, ensure_ascii=False, separators=(",", ":"))}

PREVIOUS HEADLINES:
{json.dumps(recent_headlines, ensure_ascii=False, separators=(",", ":"))}

Evaluate every candidate independently and score all seven dimensions.
Do not rewrite candidates or approve weak headlines to fill a quota. Reject
unsupported promises.

Enforce the OPEN-LOOP CTR TEST: reject any standalone quote card, poetic
contrast ("It's Not X—It's Y", "It Feels X Before It Feels Y"), or any
WHEN/IF headline that lacks an unresolved forward pointer ("These [N] ...")
requiring a click to read the article.

Return one evaluation for every candidate using the required JSON structure.
"""


# ---------------------------------------------------------------------------
# CANDIDATE CLEANING AND INDEPENDENT EVALUATION
# ---------------------------------------------------------------------------

def _clean_candidates(data: dict) -> list[dict]:
    raw_candidates = data.get("candidates") or []
    cleaned = []
    seen = set()

    for item in raw_candidates:
        if not isinstance(item, dict):
            continue

        headline = re.sub(
            r"\s+", " ", str(item.get("headline", ""))
        ).strip().strip('"“”')

        if not headline:
            continue

        key = _normalise_headline(headline)
        if not key or key in seen:
            continue

        seen.add(key)

        try:
            score = float(
                item.get("generation_score", item.get("score", 0))
            )
        except (TypeError, ValueError):
            score = 0.0

        cleaned.append({
            "family": str(item.get("family", "")).strip(),
            "headline": headline,
            "score": score,
            "angle": str(item.get("angle", "")).strip(),
            "curiosity_mechanism": str(
                item.get("curiosity_mechanism", "")
            ).strip(),
        })

    return cleaned


def _evaluate_candidates(
    title: str,
    body: str,
    analysis: dict,
    candidates: list[dict],
    recent_headlines: list[str],
) -> list[dict]:
    prompt = _build_evaluation_prompt(
        title, body, analysis, candidates, recent_headlines
    )

    result = _call_model(
        EVALUATION_SYSTEM_PROMPT,
        prompt,
        temperature=0.1,
        max_completion_tokens=4096,
        stage="evaluation",
    )

    evaluations = result.get("evaluations")

    if not isinstance(evaluations, list) or not evaluations:
        raise ValueError(
            "Editorial evaluator returned no valid evaluations."
        )

    return evaluations


def _approved_candidate_headlines(
    candidates: list[dict],
    evaluations: list[dict],
) -> list[str]:
    candidate_by_key = {
        _normalise_headline(item["headline"]): item
        for item in candidates
    }

    approved = []

    for evaluation in evaluations:
        if not isinstance(evaluation, dict):
            continue

        key = _normalise_headline(
            str(evaluation.get("headline", "")).strip()
        )

        candidate = candidate_by_key.get(key)

        if not candidate or evaluation.get("approved") is not True:
            continue

        if _is_quote_like_or_slogan(candidate["headline"]):
            continue

        if _is_closed_loop_conditional(
            candidate["headline"], candidate.get("family", "")
        ):
            continue

        try:
            score = float(evaluation.get("score", 0))
        except (TypeError, ValueError):
            score = 0.0

        dimensions = evaluation.get("dimensions") or {}

        if not isinstance(dimensions, dict):
            dimensions = {}

        try:
            fidelity = float(dimensions.get("article_fidelity", 0))
            clarity = float(dimensions.get("subject_clarity", 0))
            specificity = float(dimensions.get("specificity", 0))
            curiosity = float(dimensions.get("curiosity", 0))
            readability = float(
                dimensions.get("pinterest_readability", 0)
            )
        except (TypeError, ValueError):
            fidelity = clarity = specificity = curiosity = readability = 0

        if (
            score < 8
            or fidelity < 8
            or clarity < 7
            or specificity < 7
            or curiosity < 8
            or readability < 7
        ):
            continue

        candidate["score"] = score
        candidate["evaluation_reason"] = str(
            evaluation.get("reason", "")
        ).strip()
        candidate["dimensions"] = dimensions

        approved.append(candidate["headline"])

    return approved


def _select_valid_result(
    data: dict,
    recent_headlines: list[str],
    approved_headlines: list[str] | None = None,
) -> dict:
    candidates = _clean_candidates(data)

    if not candidates:
        raise ValueError("Headline model returned no usable candidates.")

    history = [
        str(item).strip()
        for item in recent_headlines
        if item and str(item).strip()
    ]

    history_keys = {
        _normalise_headline(item) for item in history
    }

    if approved_headlines is None:
        approved_keys = {
            _normalise_headline(item["headline"])
            for item in candidates
            if not _is_quote_like_or_slogan(item["headline"])
            and not _is_closed_loop_conditional(
                item["headline"], item.get("family", "")
            )
        }
    else:
        approved_keys = {
            _normalise_headline(item)
            for item in approved_headlines
        }

    available = []

    for candidate in candidates:
        headline = candidate["headline"]
        key = _normalise_headline(headline)

        if key in history_keys or key not in approved_keys:
            continue

        if _is_quote_like_or_slogan(headline):
            continue

        if _is_closed_loop_conditional(
            headline, candidate.get("family", "")
        ):
            continue

        if any(
            _similarity(headline, old) >= 0.90
            for old in history
        ):
            continue

        available.append(candidate)

    if not available:
        raise ValueError(
            "No sufficiently strong, approved and unused headline remains. "
            "The system will not select a rejected candidate or reuse a "
            "previous headline."
        )

    selected = max(
        available,
        key=lambda item: (
            item["score"]
            + (
                0.35
                if _is_numbered_headline(item["headline"])
                else 0
            )
        ),
    )

    blue_words = data.get("blue_words", [])

    if not isinstance(blue_words, list):
        blue_words = []

    headline_lower = selected["headline"].casefold()

    blue_words = [
        str(word).strip()
        for word in blue_words
        if str(word).strip()
        and str(word).strip().casefold() in headline_lower
    ][:4]

    return {
        "headline": selected["headline"],
        "blue_words": blue_words,
        "emotion": str(data.get("emotion", "")).strip(),
        "family": selected["family"] or str(
            data.get("selected_family", "")
        ).strip(),
        "editorial_angle": selected["angle"] or str(
            data.get("editorial_angle", "")
        ).strip(),
        "candidates": candidates,
    }


# ---------------------------------------------------------------------------
# PUBLIC FUNCTION — KEEP THIS INTERFACE COMPATIBLE WITH main.py
# ---------------------------------------------------------------------------

def generate_headline(
    title: str,
    body: str,
    previous_headline: str = "",
    recent_headlines: list[str] | None = None,
) -> dict:
    if not title or not title.strip():
        raise ValueError("Article title is required.")

    if not body or not body.strip():
        raise ValueError("Article body is required.")

    history = list(recent_headlines or [])

    if previous_headline and previous_headline not in history:
        history.append(previous_headline)

    deduplicated = []
    seen = set()

    for item in history:
        if not item:
            continue

        key = _normalise_headline(str(item))

        if key and key not in seen:
            seen.add(key)
            deduplicated.append(str(item).strip())

    history = deduplicated

    log.info(
        "  Editorial : analysing complete article (%s characters)",
        len(body),
    )

    # Stage 1: the only stage that receives the complete article.
    analysis = _analyse_article(title, body)

    log.info(
        "  Article   : %s",
        str(analysis.get("central_subject", ""))[:120],
    )

    log.info(
        "  Numbering : supported=%s; maximum honest count=%s",
        analysis.get("numbered_headline_supported"),
        analysis.get("maximum_honest_count"),
    )

    # Stage 2: generate ten distinct angles from the evidence packet.
    generated = _call_model(
        GENERATION_SYSTEM_PROMPT,
        _build_headline_prompt(title, body, analysis, history),
        temperature=0.8,
        max_completion_tokens=4096,
        stage="generation",
    )

    candidates = _clean_candidates(generated)

    if not candidates:
        raise ValueError(
            "Headline generation returned no usable candidates."
        )

    numbered_count = sum(
        1 for item in candidates
        if _is_numbered_headline(item["headline"])
    )

    when_count = sum(
        1 for item in candidates
        if item["family"] == "when_conditional_revelation"
    )

    if_count = sum(
        1 for item in candidates
        if item["family"] == "if_conditional_discovery"
    )

    log.info(
        "  Generated : %s candidates; %s numbered; %s WHEN; %s IF",
        len(candidates),
        numbered_count,
        when_count,
        if_count,
    )

    # Stage 3: independently score the exact candidate wording.
    evaluations = _evaluate_candidates(
        title,
        body,
        analysis,
        candidates,
        history,
    )

    approved = _approved_candidate_headlines(
        candidates,
        evaluations,
    )

    generated["candidates"] = candidates

    log.info(
        "  Evaluated : %s approved out of %s",
        len(approved),
        len(candidates),
    )

    selected = _select_valid_result(
        generated,
        history,
        approved_headlines=approved,
    )

    log.info("  Selected  : %s", selected["headline"])

    return selected
