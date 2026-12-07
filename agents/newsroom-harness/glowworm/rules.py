# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#      http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Lexicons and regex patterns for Glowworm Newsroom's deterministic style linter."""

import re

# Generic LLM / corporate buzzword slop to block
CORPORATE_AI_SLOP_PHRASES = (
    "delve",
    "delving",
    "testament to",
    "tapestry",
    "paradigm shift",
    "synergies",
    "synergy",
    "in today's fast-paced",
    "in today’s fast-paced",
    "unlock unprecedented",
    "game-changer",
    "game changer",
    "circle back",
    "low-hanging fruit",
    "boil the ocean",
    "move the needle",
    "in conclusion",
    "to summarize",
)

# Informal Substack / tabloid / snark / colloquialisms unsuited for flagship executive prose
INFORMAL_SLANG_PATTERNS = (
    (r"\buh oh\b", "uh oh"),
    (r"\blike magic\b", "like magic"),
    (r"\bcheap lawn chair\b", "cheap lawn chair"),
    (r"\btook its head off\b", "took its head off"),
    (r"\blet it rip\b", "let it rip"),
    (r"\bmakes? my (?:brain|butt) itch\b", "makes my brain/butt itch"),
    (r"\bbad guys\b", "bad guys"),
    (r"\bbabysitting\b", "babysitting"),
    (r"\bcrazy AI age\b", "crazy AI age"),
    (r"\bthe truth was ugly\b", "the truth was ugly"),
    (r"\bscares the cr\*?p\b", "scares the cr*p"),
    (r"\bhairy ass\b", "hairy ass"),
    (r"\bf\*cking\b", "f*cking"),
    (r"\bfucking\b", "fucking"),
    (r"\bbullshit\b", "bullshit"),
    (r"\bdumb(?!\s+(?:pipes?|terminals?)\b)\b", "dumb"),
    (r"\bstupid\b", "stupid"),
)

# Diminishing / stereotyped / trivializing phrases
DIMINISHING_STEREOTYPE_PATTERNS = (
    (r"\bcopy(?:ing)? each other['’]s homework\b", "copying each other's homework"),
    (r"\bhomework\b", "homework"),
    (r"\bdate their own\b", "date their own"),
    (r"\bdating\b", "dating"),
    (r"\bpeople-pleaser\b", "people-pleaser"),
    (r"\bmake (?:me|you|us) happy\b", "make me/you happy"),
    (r"\bmake (?:me|you|us) smile\b", "make me/you smile"),
    (r"\bgrumpy\b", "grumpy"),
    (r"\bsuper adaptable\b", "super adaptable"),
)

# Weak hedging ("safety pants") — flagship executive prose uses direct certainty
WEAK_HEDGE_PHRASES = (
    "it might be argued that",
    "one could potentially",
    "it seems possible that",
    "perhaps one might",
    "arguably it could be said",
)

# Dry academic / generic subheadings to avoid
BORING_SUBHEADING_PATTERNS = (
    r"^introduction$",
    r"^background$",
    r"^conclusion$",
    r"^summary$",
    r"^discussion$",
    r"^methodology$",
    r"^results$",
    r"^related work$",
    r"^abstract$",
    r"^references$",
)

# Formulaic commitment/pledge closing headings that made executive posts sound identical.
# Kept CANNED_CLOSING_HEADINGS for backward compatibility alongside regex patterns.
CANNED_CLOSING_HEADINGS = (
    "our commitments to you",
    "what we commit to you",
)

CANNED_CLOSING_HEADING_PATTERNS = (
    r"^our\s+commitments?\s+to\b",
    r"^what\s+we\s+commit\s+to\b",
    r"^our\s+promises?(?:\s+(?:to|as|for)\b|$)",
)

# Raw academic paper notation that should be translated into executive prose
RAW_ACADEMIC_JARGON_PATTERNS = (
    (r"\bC0[1-9]\b|\bC1[0-9]\b", "internal condition code (C01-C19)"),
    (r"\bp\s*[=<]\s*0\.\d+|\bp\s*=\s*\d+(?:\.\d+)?\s*[×xeE-]", "raw p-value notation"),
    (r"\bd['′]\s*=\s*\d", "raw signal-detection d' notation"),
    (r"\bMcNemar\b", "McNemar test jargon"),
    (r"\bHolm[–-]Bonferroni\b", "Holm-Bonferroni jargon"),
    (r"\bBCa bootstrap\b", "BCa bootstrap jargon"),
)

# First-person singular pronouns (blocked outside quotes in flagship executive profile)
FIRST_PERSON_SINGULAR_RE = re.compile(r"\b(I|me|my|mine|myself|I'm|I’m|I've|I’ve|I'd|I’d|I'll|I’ll)\b")

# Enterprise collective + customer-direct pronouns (hallmark of flagship executive voice)
ENTERPRISE_PRONOUN_RE = re.compile(r"\b(we|our|ours|us|you|your|yours)\b", re.IGNORECASE)
COLLECTIVE_AUTHORITY_RE = re.compile(r"\b(we|our|ours|us)\b", re.IGNORECASE)

# Wordy / padded phrases that bloat executive prose and slow down reading
WORDY_FILLER_PATTERNS = (
    (r"\bin order to\b", "in order to (use 'to')"),
    (r"\bon a daily basis\b", "on a daily basis (use 'daily' or 'every day')"),
    (r"\bdue to the fact that\b", "due to the fact that (use 'because')"),
    (r"\bhas the ability to\b", "has the ability to (use 'can')"),
    (r"\bhave the ability to\b", "have the ability to (use 'can')"),
    (r"\bfor the purpose of\b", "for the purpose of (use 'for' or 'to')"),
    (r"\bin the event that\b", "in the event that (use 'if')"),
    (r"\bwith respect to\b", "with respect to (use 'about' or 'on')"),
    (r"\ba large number of\b", "a large number of (use 'many' or a concrete number)"),
    (r"\bjust as much as\b", "just as much as (tighten comparison)"),
    (r"\bminimal engineering (?:effort|overhead)\b", "minimal engineering effort/overhead (use 'fast' or 'simple')"),
    (r"\bin frequency and sophistication\b", "in frequency and sophistication (keep concise)"),
)

# Enterprise Trust, Governance, Ecosystem & Full-Stack vocabulary
ENTERPRISE_TRUST_PILLAR_TERMS = (
    "governance",
    "governed",
    "security",
    "secure",
    "identity",
    "permissions",
    "access controls",
    "audit",
    "compliance",
    "sovereignty",
    "privacy",
    "in place",
    "systems of record",
    "open",
    "ecosystem",
    "partner",
    "partners",
    "full stack",
    "cost",
    "price-performance",
)

# Closing signals across all 6 Beat 7 executive outro archetypes:
# 1) Action/Launch Ramp, 2) Practical First-Steps Playbook, 3) Looking Ahead,
# 4) Decision Framework / Takeaway, 5) Minimalist Narrative Callback,
# 6) Open-Stack / Community Invitation (plus legacy signals for compatibility).
COMMITMENT_CLOSING_TERMS = (
    # Action / Launch Ramp
    "available",
    "preview",
    "general availability",
    "today",
    "get started",
    "start building",
    "quickstart",
    "documentation",
    "console",
    "try it",
    "learn more",
    # Practical First-Steps Playbook
    "into practice",
    "next steps",
    "first step",
    "first steps",
    "start small",
    "start with",
    # Looking Ahead / Next Bottleneck
    "looking ahead",
    "what's next",
    "road ahead",
    "next frontier",
    "on the horizon",
    "roadmap",
    # Decision Framework / Executive Takeaway
    "takeaway",
    "bottom line",
    "choosing the right",
    "before you deploy",
    # Narrative Callback & Resource / Open-Stack Invitation
    "explore",
    "read the",
    "reference guide",
    "developer guide",
    "open stack",
    "open source",
    "community",
    "repository",
    "invite",
    # Legacy signals retained for backward compatibility
    "commitment",
    "commitments",
    "just the beginning",
    "ready to work",
)

EMOJI_RE = re.compile(
    "["
    "\U0001F300-\U0001F5FF"
    "\U0001F600-\U0001F64F"
    "\U0001F680-\U0001F6FF"
    "\U0001F700-\U0001F77F"
    "\U0001F780-\U0001F7FF"
    "\U0001F800-\U0001F8FF"
    "\U0001F900-\U0001F9FF"
    "\U0001FA00-\U0001FA6F"
    "\U0001FA70-\U0001FAFF"
    "\u2600-\u26FF"
    "\u2700-\u27BF"
    "]+",
    flags=re.UNICODE,
)

# ---------------------------------------------------------------------------
# V2 Trust, Privacy, Bias & Modern AI Syntactic-Tic Rules
# ---------------------------------------------------------------------------

PLACEHOLDER_EMAIL_DOMAINS = frozenset({
    "example.com",
    "example.org",
    "example.net",
    "example.edu",
    "localhost.localdomain",
})

PLACEHOLDER_SECRET_MARKERS = (
    "YOUR_API_KEY",
    "REPLACE_ME",
    "PLACEHOLDER",
    "XXXX",
    "<KEY>",
    "EXAMPLE",
)

PRIVACY_INTERNAL_LINK_PATTERNS = (
    (
        r"https?://(?:go|who|b|cl)(?:\.corp\.[A-Za-z0-9.-]+)?(?:/[^\s)\"'>]*)?(?=$|[\s)\"'>])",
        "internal corporate URL",
    ),
    (
        r"https?://(?:corp|internal|intranet|staging)(?:\.[A-Za-z0-9.-]+)?(?:/[^\s)\"'>]*)?(?=$|[\s)\"'>])",
        "internal corporate URL",
    ),
    (
        r"(?<![A-Za-z0-9._/:-])\b(?:go|who|b)/[A-Za-z0-9][A-Za-z0-9._-]*",
        "internal shortlink/handle",
    ),
)

PRIVACY_SECRET_PATTERNS = (
    (r"\bAIza[0-9A-Za-z\-_]{35}\b", "Google API key"),
    (r"\bsk-(?:proj-|ant-)?[A-Za-z0-9\-_]{20,}\b", "API secret key"),
    (r"\bgh[pousr]_[A-Za-z0-9]{20,}\b", "GitHub token"),
    (r"\bAKIA[0-9A-Z]{16}\b", "AWS access key"),
    (r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----", "PEM private key header"),
)

PRIVACY_EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+))\b")
PRIVACY_SSN_RE = re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")

# High-precision exclusionary/biased tech & editorial terms (checked outside direct quotes)
BIAS_EXCLUSIONARY_PATTERNS = (
    (r"\bmaster[/\-]slave\b", "master/slave"),
    (r"\bwhitelist(?:ed|ing|s)?\b", "whitelist"),
    (r"\bblacklist(?:ed|ing|s)?\b", "blacklist"),
    (r"\bsanity check\b", "sanity check"),
    (r"\bman-hours\b", "man-hours"),
    (r"\bmanpower\b", "manpower"),
    (r"\b(?:you|hey)\s+guys\b", "you/hey guys"),
    (r"\bcrippled\b", "crippled"),
    (r"\binsane\b", "insane"),
)

# Modern LLM structural/syntactic tics (tuple: pattern, label, case_sensitive)
MODERN_AI_TIC_PATTERNS = (
    (
        r"\bnot just [^.!?]{1,50}(?:,|—|--)\s*(?:it['’]s|they['’]re|but also)\b",
        "contrastive pivot ('not just X — it's Y')",
        False,
    ),
    (r"\bisn['’]t just about\b", "contrastive pivot ('isn't just about')", False),
    (r"\bmore than just a\b", "contrastive pivot ('more than just a')", False),
    (
        r"\bit['’]s not about [^.!?]{1,45}[,;—]\s*it['’]s about\b",
        "contrastive pivot ('it's not about X, it's about Y')",
        False,
    ),
    (r"\bthe result\?", "formulaic transition ('The result?')", False),
    (r"\bthe bottom line\?", "formulaic transition ('The bottom line?')", False),
    (r"(?:^|[.!?]\s+)Enter\s+[A-Z][A-Za-z0-9-]+\b", "formulaic opener ('Enter <Product>')", True),
    (r"\bin an era (?:of|where)\b", "formulaic framing ('in an era of/where')", False),
    (r"\bat the end of the day\b", "cliché closer ('at the end of the day')", False),
    (r"\bthe future of [^.!?]{1,35} is here\b", "cliché closer ('the future of ... is here')", False),
    (r"\blet['’]s be honest\b", "filler transition ('let's be honest')", False),
    (
        r"\b(?:(?:it|this|that)\s+(?:isn['’]t|is\s+not|wasn['’]t|was\s+not)|(?:it['’]s|that['’]s)\s+not)\s+"
        r"(?!(?:just\s+)?about\b)[^.!?;\n]{1,50}[;.]\s+(?:it['’]s|it\s+is|that['’]s|that\s+is)\b",
        "contrastive reversal ('isn't X; it's Y' / 'isn't X. It's Y')",
        False,
    ),
    (
        r"\b(?:(?:they|these|those)\s+(?:aren['’]t|are\s+not|weren['’]t|were\s+not)|they['’]re\s+not)\s+"
        r"(?!(?:just\s+)?about\b)[^.!?;\n]{1,50}[;.]\s+(?:they['’]re|they\s+are)\b",
        "contrastive reversal ('aren't X; they're Y')",
        False,
    ),
    (r"\bbeneath the surface\b", "stock AI transition ('beneath the surface')", False),
)

TRANSITION_CRUTCH_RE = re.compile(
    r"(?:^|[.!?:]\s+)(Moreover|Furthermore|Consequently|Additionally|In addition|Ultimately),"
)
MIN_TRANSITION_CRUTCHES_FOR_WARNING = 2

MAX_EM_DASHES_PER_1K = 4.0
MIN_EM_DASHES_FOR_WARNING = 4

MAX_AIR_QUOTES_PER_1K = 5.0
MIN_AIR_QUOTES_FOR_WARNING = 4

MAX_TRIPLETS_PER_1K = 4.5
MIN_TRIPLETS_FOR_WARNING = 4
MAX_CONSECUTIVE_TRIPLET_PARAGRAPHS = 3

