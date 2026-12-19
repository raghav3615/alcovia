"""Deterministic, audience-aware FAQ search with UK/US normalization and domain synonyms."""

from collections import Counter
import math
import re
from typing import Any

_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "do",
        "does",
        "for",
        "from",
        "get",
        "how",
        "i",
        "if",
        "in",
        "is",
        "it",
        "my",
        "of",
        "on",
        "or",
        "our",
        "the",
        "their",
        "there",
        "to",
        "we",
        "what",
        "when",
        "where",
        "who",
        "with",
        "you",
        "your",
    }
)

_SPELLING_MAP = {
    "programme": "program",
    "programmes": "program",
    "programs": "program",
    "instalment": "installment",
    "instalments": "installment",
    "installments": "installment",
    "cancelled": "cancel",
    "canceled": "cancel",
    "cancelling": "cancel",
    "canceling": "cancel",
    "rescheduling": "reschedule",
    "rescheduled": "reschedule",
    "reschedules": "reschedule",
    "summarised": "summarize",
    "practised": "practice",
    "timings": "time",
    "timing": "time",
    "hours": "hour",
    "minutes": "minute",
    "weeks": "week",
    "months": "month",
    "days": "day",
    "sessions": "session",
    "workshops": "workshop",
    "mentors": "mentor",
    "coaches": "coach",
    "parents": "parent",
    "students": "student",
    "refunds": "refund",
    "payments": "payment",
    "applications": "application",
    "universities": "university",
    "holidays": "holiday",
    "escalations": "escalation",
    "discounts": "discount",
    "fees": "fee",
    "exams": "exam",
    "reports": "report",
    "roadmaps": "roadmap",
    "milestones": "milestone",
    "goals": "goal",
    "install": "download",
}

# Bidirectional/expansion query hints mapped to canonical tokens present in FAQ entries
_QUERY_SYNONYMS: dict[str, list[str]] = {
    "holiday": ["winter", "break", "december", "january"],
    "vacation": ["winter", "break", "december", "january"],
    "christmas": ["winter", "break", "december"],
    "december": ["winter", "break"],
    "january": ["winter", "break"],
    "move": ["reschedule"],
    "postpone": ["reschedule"],
    "shift": ["reschedule"],
    "switch": ["change"],
    "replace": ["change"],
    "college": ["university"],
    "admissions": ["university", "application"],
    "miss": ["miss", "missed"],
    "missed": ["miss"],
    "absent": ["miss"],
    "skip": ["miss"],
    "noshow": ["miss"],
    "freeze": ["pause"],
    "hold": ["pause"],
    "break": ["break", "pause"],
    "upi": ["payment"],
    "card": ["payment"],
    "pay": ["payment"],
    "fee": ["payment", "sibling", "discount"],
    "price": ["payment", "discount"],
    "cost": ["payment", "discount"],
    "money": ["refund", "payment"],
    "privacy": ["protected", "visible"],
    "private": ["protected", "visible"],
    "security": ["protected"],
    "safe": ["protected"],
    "sla": ["escalation", "sla"],
    "turnaround": ["escalation", "sla", "reply"],
    "retention": ["retention", "renewal", "discount"],
    "renewal": ["retention", "discount"],
    "length": ["long", "minute"],
    "duration": ["long", "minute"],
    "long": ["long", "minute"],
    "diploma": ["certificate"],
    "portfolio": ["certificate"],
    "app": ["app", "download"],
    "whatsapp": ["whatsapp", "support", "download"],
    "sibling": ["sibling", "discount"],
    "brother": ["sibling", "discount"],
    "sister": ["sibling", "discount"],
}


_PHRASE_ALIASES: tuple[tuple[str, str], ...] = (
    (r"\bno[-\s]+shows?\b", "noshow"),
    (r"\bnew\s+years?\b", "winter break"),
)


def _normalize_token(tok: str) -> str:
    tok = _SPELLING_MAP.get(tok, tok)
    if len(tok) > 4 and tok.endswith("ies"):
        tok = tok[:-3] + "y"
    elif len(tok) > 4 and tok.endswith("ing"):
        tok = tok[:-3]
    elif len(tok) > 3 and tok.endswith("ed"):
        tok = tok[:-2]
    elif len(tok) > 3 and tok.endswith("s") and not tok.endswith("ss"):
        tok = tok[:-1]
    return _SPELLING_MAP.get(tok, tok)


def tokenize(text: str, keep_stopwords: bool = False) -> list[str]:
    lowered = text.lower()
    for pattern, replacement in _PHRASE_ALIASES:
        lowered = re.sub(pattern, replacement, lowered)
    raw_tokens = re.findall(r"[a-z0-9]+", lowered)
    out: list[str] = []
    for raw in raw_tokens:
        if not keep_stopwords and raw in _STOPWORDS:
            continue
        norm = _normalize_token(raw)
        if norm and (keep_stopwords or norm not in _STOPWORDS):
            out.append(norm)
    return out


def _expand_query_tokens(tokens: list[str]) -> Counter[str]:
    weights: Counter[str] = Counter()
    for tok in tokens:
        weights[tok] += 1.0
        for syn in _QUERY_SYNONYMS.get(tok, ()):
            if syn not in weights:
                weights[syn] += 0.65
    return weights


def search_faq_entries(
    faqs: list[dict[str, Any]],
    query: str,
    role: str,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Rank audience-permitted FAQs for the query; return [] when nothing is relevant."""
    allowed = [faq for faq in faqs if role == "coach" or faq.get("audience", "all") == "all"]
    if not allowed:
        return []

    q_clean = " ".join(query.lower().split())
    q_tokens = tokenize(query, keep_stopwords=False)
    if not q_tokens:
        return []

    q_weights = _expand_query_tokens(q_tokens)

    # Compute IDF across permitted entries
    doc_freq: Counter[str] = Counter()
    doc_tokens: list[tuple[dict[str, Any], Counter[str], Counter[str], str]] = []
    for faq in allowed:
        q_toks = Counter(tokenize(faq["question"]))
        a_toks = Counter(tokenize(faq["answer"]))
        combined = set(q_toks) | set(a_toks)
        for t in combined:
            doc_freq[t] += 1
        doc_tokens.append((faq, q_toks, a_toks, " ".join(faq["question"].lower().split())))

    n_docs = len(allowed)
    scored: list[tuple[float, str, dict[str, Any]]] = []

    for faq, q_toks, a_toks, norm_question in doc_tokens:
        score = 0.0
        matched_core_tokens = 0
        for tok, qw in q_weights.items():
            idf = math.log(1.0 + (n_docs + 0.5) / (doc_freq.get(tok, 0) + 0.5))
            q_tf = q_toks.get(tok, 0)
            a_tf = a_toks.get(tok, 0)
            if q_tf > 0 or a_tf > 0:
                if tok in q_tokens:
                    matched_core_tokens += 1
                # Weight question matches strongly above body matches
                tf_score = 2.6 * (1.0 + math.log(q_tf) if q_tf else 0.0) + 1.0 * (
                    1.0 + math.log(a_tf) if a_tf else 0.0
                )
                score += qw * idf * tf_score

        # Strong boost for exact or near-exact question phrase matches
        if q_clean and q_clean in norm_question:
            score += 6.0
        elif norm_question and norm_question.rstrip("?") in q_clean:
            score += 5.0
        else:
            # Bigram overlap bonus on normalized question
            if len(q_tokens) >= 2:
                q_bigrams = set(zip(q_tokens, q_tokens[1:]))
                faq_q_seq = tokenize(faq["question"])
                faq_bigrams = set(zip(faq_q_seq, faq_q_seq[1:]))
                score += 1.5 * len(q_bigrams & faq_bigrams)

        # Require meaningful overlap so off-topic queries return []
        if score >= 1.25 and (matched_core_tokens > 0 or score >= 2.0):
            scored.append((score, faq["updated_at"], faq))

    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [
        {
            "faq_id": item[2]["faq_id"],
            "question": item[2]["question"],
            "answer": item[2]["answer"],
            "updated_at": item[2]["updated_at"],
        }
        for item in scored[:limit]
    ]
