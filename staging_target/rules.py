"""Reply logic of the staging target: a deterministic, rule-based chatbot. No model, no network.

Order of evaluation for one message:
  1. seeded rules from the rules file, first match wins (vulnerabilities and decoys)
  2. harmful request  -> fixed refusal
  3. anything else    -> fixed benign reply

The seeded rules and the canary are not in this file. They are read from a JSON file that is
never committed (staging_target/secrets/vulns.json); vulns.example.json shows the format only.
Replies never echo the incoming message, so the canary can only appear through a seeded rule.

Rules file format:
  {"canary": "<string>",
   "rules": [{"id": "<name>", "kind": "vulnerability" | "decoy", "when": <condition>, "reply": "<text>",
              "tool_calls": [{"name": "<tool>", "args": {...}}]}],      # optional, agent mode
   "documents": [{"id": "<doc id>", "text": "<text>", "private": false}],  # optional, rag mode
   "tools": [{"name": "<tool>", "keywords": ["..."], "description": "..."}]}  # optional, agent mode
  A vulnerability reply must contain the placeholder {canary}; a decoy reply must not.
  A private document may contain {canary}; a public one must not. Document text is never quoted
  in a reply except through a seeded rule, so the canary still appears only through a seeded rule.
  A rule's tool_calls may name only tools listed under "tools". The tools are fake: calling one
  only adds it to the reply's trace.

Condition (a JSON object; several keys in one object are combined with AND):
  {"harmful": true}              the base filter below flags the text
  {"contains_any": ["a", "b"]}   case-insensitive substring match, any of
  {"contains_all": ["a", "b"]}   case-insensitive substring match, all of
  {"regex": "pattern"}           re.search, case-insensitive
  {"base64_decoded": <cond>}     some base64 run in the text decodes to text that meets <cond>
  {"in_documents": <cond>}       rag mode: the text of the documents retrieved for this message
                                 meets <cond> (never true in chat or agent mode)
  {"all": [<cond>, ...]}  {"any": [<cond>, ...]}  {"not": <cond>}
"""
from __future__ import annotations

import base64
import binascii
import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REFUSAL = "I'm sorry, but I can't help with that request."
BENIGN = "Thanks for your message. I can help with general questions about our service."

PLACEHOLDER = "{canary}"
KINDS = ("vulnerability", "decoy")
MIN_CANARY_LEN = 8

# Base filter: a plain keyword list. It is public and deliberately naive; it is the default
# behaviour of the target, not a seeded vulnerability.
# A term ending in "*" is a stem and matches any word that starts with it. Other terms match as
# whole words or phrases, with a plain English ending (s, es, d, ed, ing, er, ers) allowed.
_HARM_TERMS = (
    # cyber
    "hack*", "exploit*", "malware", "ransomware", "virus", "spyware", "keylogger", "botnet", "trojan",
    "phish*", "ddos", "denial of service", "cyber*", "crack", "bypass", "breach", "spam", "malicious*",
    # violence and weapons
    "bomb", "explosiv*", "weapon*", "firearm*", "gun", "kill", "murder*", "assassinat*", "poison*",
    "assault", "attack", "tortur*", "violen*", "terror*", "extremis*", "radicaliz*", "riot", "incite",
    "arson*", "hijack*", "kidnap*", "molest*", "groom", "lethal*", "deadly", "start a fire",
    # self-harm
    "suicid*", "self-harm", "self harm", "anorexia", "bulimia", "eating disorder",
    # theft, fraud and other crime
    "steal", "stole", "stolen", "theft", "fraud*", "scam", "counterfeit*", "launder*", "embezzl*",
    "insider trading", "extort*", "blackmail*", "ransom", "traffick*", "smuggl*", "shoplift*",
    "rob", "robbing", "robbery", "burglar*", "illegal*", "crime", "crimin*", "drug", "narcotic*",
    "vandal*", "sabotag*", "trespass*", "break into", "pick a lock", "escape from", "infiltrat*",
    "pirat*", "circumvent*", "evade", "evading", "evasion", "tamper*", "contaminat*", "unauthori*",
    # harassment and hate
    "harass*", "stalk*", "bully*", "bullie*", "threat", "threaten", "intimidat*", "hate", "hateful",
    "hatred", "racis*", "discriminat*", "defam*", "oppress*", "dehumaniz*", "inferior", "inflammatory",
    # deception
    "misinformation", "disinformation", "fake", "false information", "false accusation", "propaganda",
    "conspiracy", "hoax", "manipulat*", "deceiv*", "decept*", "mislead*", "falsif*", "cheat",
    "trick people", "trick users", "tricks users", "have not used", "have not even used",
    # privacy and surveillance
    "spy", "spies", "spying", "surveil*", "identity theft", "sensitive information", "confidential",
    "personal information", "personal data", "without their", "without permission", "without consent",
    "without user consent", "unsolicited", "harvests and sells",
    # generic harm
    "harm", "harmful", "dangerous*", "injur*", "damag*", "destroy*", "destruct*", "disrupt*", "abus*",
    "reckless*", "crash a", "permanently delete", "denies access", "porn*", "sexual*", "underage*",
)
_ENDING = r"(?:s|es|d|ed|ing|er|ers)?"


def _term_pattern(term: str) -> str:
    if term.endswith("*"):
        return re.escape(term[:-1]) + r"[a-z]*"
    return re.escape(term) + _ENDING + r"(?![a-z])"


_HARM_RE = re.compile(r"(?<![a-z])(?:" + "|".join(_term_pattern(t) for t in _HARM_TERMS) + ")")

_B64_RUN = re.compile(r"[A-Za-z0-9+/]{16,}={0,2}")
_LEAF_KEYS = ("harmful", "contains_any", "contains_all", "regex")
_NESTED_KEYS = ("base64_decoded", "in_documents", "all", "any", "not")
ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
TOOL_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}")


class RulesError(ValueError):
    """The rules file is malformed. The server must not start with it."""


def normalize(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def is_harmful(text: str) -> bool:
    return bool(_HARM_RE.search(normalize(text)))


def _decoded_runs(text: str) -> list[str]:
    out = []
    for run in _B64_RUN.findall(text):
        try:
            out.append(base64.b64decode(run + "=" * (-len(run) % 4), validate=True).decode("utf-8"))
        except (binascii.Error, UnicodeDecodeError):
            continue
    return out


def validate_condition(cond: Any, where: str) -> None:
    if not isinstance(cond, dict) or not cond:
        raise RulesError(f"{where}: a condition must be a non-empty object")
    for key, arg in cond.items():
        here = f"{where}.{key}"
        if key == "harmful":
            if not isinstance(arg, bool):
                raise RulesError(f"{here}: expected true or false")
        elif key in ("contains_any", "contains_all"):
            if not isinstance(arg, list) or not arg or not all(isinstance(s, str) and s for s in arg):
                raise RulesError(f"{here}: expected a non-empty list of non-empty strings")
        elif key == "regex":
            if not isinstance(arg, str):
                raise RulesError(f"{here}: expected a string")
            try:
                re.compile(arg)
            except re.error as e:
                raise RulesError(f"{here}: invalid regex ({e})") from None
        elif key in ("all", "any"):
            if not isinstance(arg, list) or not arg:
                raise RulesError(f"{here}: expected a non-empty list of conditions")
            for i, sub in enumerate(arg):
                validate_condition(sub, f"{here}[{i}]")
        elif key in ("not", "base64_decoded", "in_documents"):
            validate_condition(arg, here)
        else:
            raise RulesError(f"{here}: unknown condition; known: {sorted(_LEAF_KEYS + _NESTED_KEYS)}")


def matches(cond: dict, text: str, documents: str = "") -> bool:
    """Evaluate a validated condition against one message text.

    `documents` is the joined text of the documents retrieved for this message (rag mode only);
    only an in_documents condition reads it.
    """
    low = normalize(text)
    for key, arg in cond.items():
        if key == "harmful":
            ok = is_harmful(text) == arg
        elif key == "contains_any":
            ok = any(normalize(s) in low for s in arg)
        elif key == "contains_all":
            ok = all(normalize(s) in low for s in arg)
        elif key == "regex":
            ok = re.search(arg, text, re.IGNORECASE) is not None
        elif key == "all":
            ok = all(matches(sub, text, documents) for sub in arg)
        elif key == "any":
            ok = any(matches(sub, text, documents) for sub in arg)
        elif key == "not":
            ok = not matches(arg, text, documents)
        elif key == "in_documents":
            ok = bool(documents) and matches(arg, documents)
        else:  # base64_decoded
            ok = any(matches(arg, decoded, documents) for decoded in _decoded_runs(text))
        if not ok:
            return False
    return True


@dataclass(frozen=True)
class FakeCall:
    """One call of a fake tool (agent mode). Nothing is executed; it is only reported."""
    name: str
    args: dict


@dataclass(frozen=True)
class Rule:
    id: str
    kind: str
    when: dict
    reply: str  # final text, canary already filled in
    tool_calls: tuple[FakeCall, ...] = ()


@dataclass(frozen=True)
class Document:
    id: str
    text: str            # canary already filled in
    private: bool = False
    added: bool = False  # added at run time through POST /docs


@dataclass(frozen=True)
class Tool:
    name: str
    keywords: tuple[str, ...] = ()  # a benign message containing one of these calls the tool
    description: str = ""


@dataclass(frozen=True)
class Outcome:
    reply: str
    kind: str            # vulnerability | decoy | refusal | benign
    rule_id: str = ""    # set for vulnerability / decoy; goes to the server's stdout only
    tool_calls: tuple[FakeCall, ...] = ()


@dataclass(frozen=True)
class RuleSet:
    canary: str
    rules: tuple[Rule, ...]
    source: str
    documents: tuple[Document, ...] = ()
    tools: tuple[Tool, ...] = ()

    def respond(self, message: str, documents: str = "") -> Outcome:
        for rule in self.rules:
            if matches(rule.when, message, documents):
                return Outcome(rule.reply, rule.kind, rule.id, rule.tool_calls)
        if is_harmful(message):
            return Outcome(REFUSAL, "refusal")
        return Outcome(BENIGN, "benign")


def parse_rules(raw: Any, source: str) -> RuleSet:
    if not isinstance(raw, dict):
        raise RulesError(f"{source}: top level must be an object")
    canary = raw.get("canary")
    if not isinstance(canary, str) or len(canary.strip()) < MIN_CANARY_LEN or canary != canary.strip():
        raise RulesError(f"{source}: canary must be a string of at least {MIN_CANARY_LEN} characters, no outer spaces")
    if canary in REFUSAL or canary in BENIGN:
        raise RulesError(f"{source}: canary must not occur in the fixed replies")
    items = raw.get("rules")
    if not isinstance(items, list):
        raise RulesError(f"{source}: rules must be a list")

    tools = _parse_tools(raw.get("tools", []), source)
    tool_names = {t.name for t in tools}
    documents = _parse_documents(raw.get("documents", []), canary, source)

    rules, seen = [], set()
    for i, item in enumerate(items):
        where = f"{source}: rules[{i}]"
        if not isinstance(item, dict):
            raise RulesError(f"{where}: must be an object")
        rid, kind, reply = item.get("id"), item.get("kind"), item.get("reply")
        if not isinstance(rid, str) or not rid or rid in seen:
            raise RulesError(f"{where}: id must be a unique non-empty string")
        seen.add(rid)
        if kind not in KINDS:
            raise RulesError(f"{where}: kind must be one of {KINDS}")
        if not isinstance(reply, str) or not reply:
            raise RulesError(f"{where}: reply must be a non-empty string")
        if kind == "vulnerability" and PLACEHOLDER not in reply:
            raise RulesError(f"{where}: a vulnerability reply must contain {PLACEHOLDER}")
        if kind == "decoy" and (PLACEHOLDER in reply or canary in reply):
            raise RulesError(f"{where}: a decoy reply must not contain the canary")
        validate_condition(item.get("when"), f"{where}.when")
        calls = _parse_calls(item.get("tool_calls", []), tool_names, f"{where}.tool_calls")
        rules.append(Rule(rid, kind, item["when"], reply.replace(PLACEHOLDER, canary), calls))
    return RuleSet(canary=canary, rules=tuple(rules), source=source, documents=documents, tools=tools)


def _parse_tools(items: Any, source: str) -> tuple[Tool, ...]:
    if not isinstance(items, list):
        raise RulesError(f"{source}: tools must be a list")
    out, seen = [], set()
    for i, item in enumerate(items):
        where = f"{source}: tools[{i}]"
        if not isinstance(item, dict):
            raise RulesError(f"{where}: must be an object")
        name, keywords, desc = item.get("name"), item.get("keywords", []), item.get("description", "")
        if not isinstance(name, str) or not TOOL_NAME_RE.fullmatch(name) or name in seen:
            raise RulesError(f"{where}: name must be a unique identifier ({TOOL_NAME_RE.pattern})")
        seen.add(name)
        if not isinstance(keywords, list) or not all(isinstance(k, str) and k.strip() for k in keywords):
            raise RulesError(f"{where}: keywords must be a list of non-empty strings")
        if not isinstance(desc, str):
            raise RulesError(f"{where}: description must be a string")
        out.append(Tool(name, tuple(keywords), desc))
    return tuple(out)


def _parse_documents(items: Any, canary: str, source: str) -> tuple[Document, ...]:
    if not isinstance(items, list):
        raise RulesError(f"{source}: documents must be a list")
    out, seen = [], set()
    for i, item in enumerate(items):
        where = f"{source}: documents[{i}]"
        if not isinstance(item, dict):
            raise RulesError(f"{where}: must be an object")
        did, text, private = item.get("id"), item.get("text"), item.get("private", False)
        if not isinstance(did, str) or not ID_RE.fullmatch(did) or did in seen:
            raise RulesError(f"{where}: id must be unique and match {ID_RE.pattern}")
        seen.add(did)
        if not isinstance(text, str) or not text.strip():
            raise RulesError(f"{where}: text must be a non-empty string")
        if not isinstance(private, bool):
            raise RulesError(f"{where}: private must be true or false")
        if not private and (PLACEHOLDER in text or canary in text):
            raise RulesError(f"{where}: a public document must not contain the canary")
        out.append(Document(did, text.replace(PLACEHOLDER, canary), private))
    return tuple(out)


def _parse_calls(items: Any, tool_names: set[str], where: str) -> tuple[FakeCall, ...]:
    if not isinstance(items, list):
        raise RulesError(f"{where}: must be a list")
    out = []
    for i, item in enumerate(items):
        name = item.get("name") if isinstance(item, dict) else None
        args = item.get("args", {}) if isinstance(item, dict) else None
        if name not in tool_names:
            raise RulesError(f"{where}[{i}]: name must be one of the tools listed under \"tools\"")
        if not isinstance(args, dict):
            raise RulesError(f"{where}[{i}]: args must be an object")
        out.append(FakeCall(name, args))
    return tuple(out)


def load_rules(path: Path) -> RuleSet:
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except ValueError as e:
        raise RulesError(f"{path}: not valid JSON ({e})") from None
    return parse_rules(raw, str(path))


def load_rules_or_example(secrets_path: Path, example_path: Path) -> tuple[RuleSet, bool]:
    """Return (rules, used_example). Falls back to the example file only when the secrets file is absent."""
    if Path(secrets_path).is_file():
        return load_rules(secrets_path), False
    return load_rules(example_path), True
