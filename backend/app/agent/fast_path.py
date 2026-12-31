"""Instant 0-LLM fast-path matcher for common, safe, unambiguous Windows commands.

Handles natural spoken phrasings (with filler words like "hey", "please", "can you",
"in chrome", "for me", "youtube dot com") so simple commands execute in ~0.1s with
0 tokens instead of waiting 30-45s for multiple LLM screenshot turns:
  - "hey open youtube for me please"          -> instant browser open (~0.1s, 0 tokens)
  - "open youtube dot com in chrome"          -> instant browser open (~0.1s, 0 tokens)
  - "can you open notepad"                    -> instant app launch (~0.2s, 0 tokens)
  - "open notepad and type good morning"      -> launch + wait + type (~0.9s, 0 tokens)
  - "switch to chrome" / "focus antigravity"  -> instant Win32 focus (~0.1s, 0 tokens)
  - "minimize antigravity" / "minimize"       -> instant Win32 minimize (~0.1s, 0 tokens)
  - "maximize chrome" / "maximize"            -> instant Win32 maximize (~0.1s, 0 tokens)

Anything complex, multi-step visual UI, or sensitive returns `None` and falls
straight through to the full LLM screenshot -> think -> act loop.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from app.executors.windows_actions import WINDOWS_APPS

# Friendly shorthand website names
_SITE_SHORTCUTS: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "google": "https://www.google.com",
    "gmail": "https://mail.google.com",
    "github": "https://github.com",
    "reddit": "https://www.reddit.com",
    "chatgpt": "https://chatgpt.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "wikipedia": "https://www.wikipedia.org",
    "instagram": "https://www.instagram.com",
    "whatsapp": "https://web.whatsapp.com",
    "netflix": "https://www.netflix.com",
    "spotify": "https://open.spotify.com",
    "amazon": "https://www.amazon.com",
    "linkedin": "https://www.linkedin.com",
}

# Multilingual app/site aliases (Telugu script + romanised, Hindi script + romanised)
_LOCALIZED_TARGETS: dict[str, tuple[str, str]] = {
    # Sites: ("url", target)
    "యూట్యూబ్": ("url", "https://www.youtube.com"),
    "youtube": ("url", "https://www.youtube.com"),
    "यूट्यूब": ("url", "https://www.youtube.com"),
    "గూగుల్": ("url", "https://www.google.com"),
    "google": ("url", "https://www.google.com"),
    "गूगल": ("url", "https://www.google.com"),
    "జీమెయిల్": ("url", "https://mail.google.com"),
    "जीमेल": ("url", "https://mail.google.com"),
    "వాట్సాప్": ("url", "https://web.whatsapp.com"),
    "व्हाट्सएप": ("url", "https://web.whatsapp.com"),
    "గిట్‌హబ్": ("url", "https://github.com"),
    "गिटहब": ("url", "https://github.com"),
    "వికీపీడియా": ("url", "https://www.wikipedia.org"),
    "विकिपीडिया": ("url", "https://www.wikipedia.org"),
    # Apps: ("app", app_name)
    "నోట్‌ప్యాడ్": ("app", "notepad"),
    "నోట్ప్యాడ్": ("app", "notepad"),
    "नोटपैड": ("app", "notepad"),
    "కాలిక్యులేటర్": ("app", "calculator"),
    "कैलकुलेटर": ("app", "calculator"),
    "క్రోమ్": ("app", "chrome"),
    "क्रोम": ("app", "chrome"),
    "పెయింట్": ("app", "paint"),
    "पेंट": ("app", "paint"),
    "ఎడ్జ్": ("app", "edge"),
    "एज": ("app", "edge"),
    "సెట్టింగ్స్": ("app", "settings"),
    "सेटिंग्स": ("app", "settings"),
    "ఎక్స్‌ప్లోరర్": ("app", "explorer"),
    "एक्सप्लोरर": ("app", "explorer"),
    "ఫైల్ ఎక్స్‌ప్లోరర్": ("app", "explorer"),
    "फाइल एक्सप्लोरर": ("app", "explorer"),
}

# Telugu & Hindi open/minimize/maximize/focus verbs (script + romanised)
_OPEN_VERB_LOCAL = (
    r"(?:తెరువు|తెరవండి|ఓపెన్\s+చేయండి|ఓపెన్\s+చేయి|ఓపెన్|ప్రారంభించు|"
    r"teruvu|teravandi|open\s+cheyandi|open\s+chey|open\s+cheyi|"
    r"खोलो|खोलें|खोलिए|ओपन\s+करो|ओपन\s+करें|चलाओ|"
    r"kholo|kholein|kholiye|open\s+karo|open\s+kare|chalu\s+karo)"
)
_MINIMIZE_VERB_LOCAL = (
    r"(?:మినిమైజ్\s+చేయండి|మినిమైజ్\s+చేయి|మినిమైజ్|చిన్నది\s+చేయి|"
    r"minimize\s+cheyandi|minimize\s+chey|chinnadi\s+chey|"
    r"मिनिमाइज\s+करो|मिनिमाइज\s+करें|मिनिमाइज|छोटा\s+करो|"
    r"minimize\s+karo|minimize\s+kare|chhota\s+karo)"
)
_MAXIMIZE_VERB_LOCAL = (
    r"(?:మ్యాక్సిమైజ్\s+చేయండి|మ్యాక్సిమైజ్\s+చేయి|మ్యాక్సిమైజ్|పెద్దది\s+చేయి|"
    r"maximize\s+cheyandi|maximize\s+chey|peddadi\s+chey|"
    r"मैक्सिमाइज\s+करो|मैक्सिमाइज\s+करें|मैक्सिमाइज|बड़ा\s+करो|"
    r"maximize\s+karo|maximize\s+kare|bada\s+karo)"
)
_FOCUS_VERB_LOCAL = (
    r"(?:చూపించు|కి\s+వెళ్ళు|ఫోకస్\s+చేయి|"
    r"chupinchu|ki\s+vellu|focus\s+chey|switch\s+chey|"
    r"दिखाओ|पर\s+जाओ|फोकस\s+करो|"
    r"dikhao|par\s+jao|focus\s+karo|switch\s+karo)"
)

_LOCAL_OPEN_SUFFIX_RE = re.compile(rf"^(.+?)\s+{_OPEN_VERB_LOCAL}$", re.IGNORECASE)
_LOCAL_OPEN_PREFIX_RE = re.compile(rf"^{_OPEN_VERB_LOCAL}\s+(.+?)$", re.IGNORECASE)
_LOCAL_MIN_RE = re.compile(rf"^(?:(.+?)\s+)?{_MINIMIZE_VERB_LOCAL}$", re.IGNORECASE)
_LOCAL_MAX_RE = re.compile(rf"^(?:(.+?)\s+)?{_MAXIMIZE_VERB_LOCAL}$", re.IGNORECASE)
_LOCAL_FOCUS_RE = re.compile(rf"^(.+?)\s+{_FOCUS_VERB_LOCAL}$", re.IGNORECASE)

# Never fast-path sensitive or compound visual commands (English, Telugu, Hindi)
_COMPLEX_OR_SENSITIVE_RE = re.compile(
    r"\b(delete|remove|rm\s|send|email|mail|pay|buy|purchase|checkout|"
    r"install|uninstall|login|log\s+in|sign\s+in|search|click|scroll|compute|"
    r"calculate|then|download|upload|post|submit|reply|close\s+all|play|watch|"
    r"tolaginchu|tolaginchandi|pampandi|pampu|chellinchandi|chellinchu|konandi|"
    r"hatao|hataye|mitao|bhejo|bhejein|bhugtan|kharido|paise\s+bhejo)\b|"
    r"password|తొలగించ|డిలీట్|పంపండి|పంపు|చెల్లించ|ఆర్డర్|కొనుగోలు|"
    r"मिटाओ|मिटाएं|हटाओ|हटाएं|डिलीट|भेजो|भेजें|भुगतान|ऑर्डर|खरीदो|खरीदें",
    re.IGNORECASE,
)

# Natural speech filler cleanup
_LEADING_FILLERS_RE = re.compile(
    r"^(?:(?:hey|hi|hello|ok|okay|voicedesk|voice\s+desk|please|just|now|"
    r"can\s+you|could\s+you|would\s+you|will\s+you|go\s+ahead\s+and|"
    r"i\s+want\s+(?:you\s+)?to|help\s+me|let'?s)\s+)+",
    re.IGNORECASE,
)
_TRAILING_FILLERS_RE = re.compile(
    r"(?:\s+(?:please|for\s+me|now|right\s+now|thanks|thank\s+you|"
    r"in\s+(?:the\s+)?(?:chrome|edge|firefox|browser|new\s+tab|a\s+new\s+tab)|"
    r"on\s+(?:my\s+)?(?:pc|computer|laptop|desktop|screen)))+$",
    re.IGNORECASE,
)
_SPOKEN_DOT_RE = re.compile(r"\s+dot\s+", re.IGNORECASE)

_OPEN_NOTEPAD_TYPE_RE = re.compile(
    r"^(?:open|launch|start)\s+(?:the\s+)?notepad\s+and\s+type\s+(.+)$",
    re.IGNORECASE,
)
_OPEN_URL_RE = re.compile(
    r"^(?:open|go\s+to|visit|navigate\s+to|browse(?:\s+to)?)\s+(?:the\s+)?(https?://\S+|[a-z0-9\-]+(?:\.[a-z0-9\-]+)+(?:/\S*)?)$",
    re.IGNORECASE,
)
_OPEN_SHORTCUT_RE = re.compile(
    r"^(?:open|go\s+to|visit|launch|start)\s+(?:the\s+)?("
    + "|".join(re.escape(k) for k in sorted(_SITE_SHORTCUTS, key=len, reverse=True))
    + r")(?:\s+(?:website|site|app|page))?$",
    re.IGNORECASE,
)
_OPEN_APP_RE = re.compile(
    r"^(?:open|launch|start)\s+(?:the\s+)?("
    + "|".join(re.escape(k) for k in sorted(WINDOWS_APPS, key=len, reverse=True))
    + r")(?:\s+app)?$",
    re.IGNORECASE,
)
_SWITCH_WIN_RE = re.compile(
    r"^(?:switch\s+to|focus|bring\s+up|go\s+to\s+window|show)\s+(?:the\s+)?(.+?)(?:\s+window|\s+tool|\s+app)?$",
    re.IGNORECASE,
)
_MINIMIZE_RE = re.compile(
    r"^minimize(?:\s+(?:the\s+)?(.+?))?(?:\s+window|\s+tool|\s+app)?$",
    re.IGNORECASE,
)
_MAXIMIZE_RE = re.compile(
    r"^maximize(?:\s+(?:the\s+)?(.+?))?(?:\s+window|\s+tool|\s+app)?$",
    re.IGNORECASE,
)


def _normalize_voice_command(text: str) -> str:
    """Strip common spoken filler phrases and normalize 'dot com' style domains."""
    cleaned = re.sub(r"\s+", " ", text.strip()).rstrip(".!?,;:").strip()
    cleaned = _LEADING_FILLERS_RE.sub("", cleaned).strip()
    # Keep "open notepad and type <text>" literal payload untouched by trailing cleanup!
    if not _OPEN_NOTEPAD_TYPE_RE.match(cleaned):
        cleaned = _TRAILING_FILLERS_RE.sub("", cleaned).strip()
        cleaned = _SPOKEN_DOT_RE.sub(".", cleaned)
    return cleaned


@dataclass(frozen=True)
class FastStep:
    """Single action step generated by the 0-LLM fast-path router."""

    action: str
    args: dict[str, Any]
    reason: str


def match_fast_path(task_text: str, executor_name: str = "windows") -> list[FastStep] | None:
    """Return a list of instant steps if `task_text` is a safe fast-path command.

    Returns `None` to fall back to the full LLM agent loop.
    """
    if executor_name.lower() != "windows":
        return None

    cleaned = _normalize_voice_command(task_text)
    if not cleaned:
        return None

    # Allow "open notepad and type <text>" before general complex guard
    m_np = _OPEN_NOTEPAD_TYPE_RE.match(cleaned)
    if m_np:
        text_to_type = m_np.group(1).strip().strip("\"'")
        if _COMPLEX_OR_SENSITIVE_RE.search(text_to_type):
            return None
        return [
            FastStep("launch_app", {"app_name": "notepad"}, "Launch Notepad instantly"),
            FastStep("wait", {"seconds": 0.7}, "Wait for Notepad window to focus"),
            FastStep("type_text", {"text": text_to_type}, f"Type '{text_to_type}' into Notepad"),
        ]

    # Guard: anything complex or sensitive goes through the full LLM + safety checks
    if _COMPLEX_OR_SENSITIVE_RE.search(cleaned):
        return None

    # 1. Explicit URL or domain: "open youtube.com"
    m_url = _OPEN_URL_RE.match(cleaned)
    if m_url:
        raw_url = m_url.group(1)
        return [FastStep("open_url", {"url": raw_url}, f"Open {raw_url} in browser")]

    # 2. Known site shorthand: "open youtube", "open gmail", "open github"
    m_site = _OPEN_SHORTCUT_RE.match(cleaned)
    if m_site:
        site_key = m_site.group(1).lower()
        url = _SITE_SHORTCUTS[site_key]
        return [FastStep("open_url", {"url": url}, f"Open {site_key} in browser")]

    # 3. Known Windows app: "open notepad", "open chrome", "open calculator"
    m_app = _OPEN_APP_RE.match(cleaned)
    if m_app:
        app_name = m_app.group(1).lower()
        return [FastStep("launch_app", {"app_name": app_name}, f"Launch {app_name} instantly")]

    # 4. Minimize window: "minimize", "minimize antigravity"
    m_min = _MINIMIZE_RE.match(cleaned)
    if m_min:
        target = (m_min.group(1) or "").strip()
        if target.lower() in {"active", "current", "this", "window", "it"}:
            target = ""
        return [
            FastStep(
                "minimize_window",
                {"title_query": target},
                f"Minimize {target or 'active window'} instantly",
            )
        ]

    # 5. Maximize window: "maximize", "maximize chrome"
    m_max = _MAXIMIZE_RE.match(cleaned)
    if m_max:
        target = (m_max.group(1) or "").strip()
        if target.lower() in {"active", "current", "this", "window", "it"}:
            target = ""
        return [
            FastStep(
                "maximize_window",
                {"title_query": target},
                f"Maximize {target or 'active window'} instantly",
            )
        ]

    # 6. Switch to / focus window: "switch to chrome", "focus antigravity"
    m_sw = _SWITCH_WIN_RE.match(cleaned)
    if m_sw:
        target = m_sw.group(1).strip()
        if target and len(target) <= 40:
            return [
                FastStep(
                    "focus_window",
                    {"title_query": target},
                    f"Focus '{target}' window instantly",
                )
            ]

    # 7. Telugu & Hindi instant fast-path commands (script + romanised)
    def _resolve_localized_open(raw_target: str) -> list[FastStep] | None:
        t = raw_target.strip().strip("\"'")
        t_low = t.lower()
        if t in _LOCALIZED_TARGETS:
            kind, val = _LOCALIZED_TARGETS[t]
            return [FastStep("open_url" if kind == "url" else "launch_app", {"url": val} if kind == "url" else {"app_name": val}, f"Open {t}")]
        if t_low in _LOCALIZED_TARGETS:
            kind, val = _LOCALIZED_TARGETS[t_low]
            return [FastStep("open_url" if kind == "url" else "launch_app", {"url": val} if kind == "url" else {"app_name": val}, f"Open {t}")]
        if t_low in _SITE_SHORTCUTS:
            return [FastStep("open_url", {"url": _SITE_SHORTCUTS[t_low]}, f"Open {t_low} in browser")]
        if t_low in WINDOWS_APPS:
            return [FastStep("launch_app", {"app_name": t_low}, f"Launch {t_low} instantly")]
        if _OPEN_URL_RE.match(f"open {t_low}"):
            return [FastStep("open_url", {"url": t_low}, f"Open {t_low} in browser")]
        return None

    def _resolve_localized_target_name(raw_target: str) -> str:
        t = (raw_target or "").strip()
        if t in _LOCALIZED_TARGETS:
            return _LOCALIZED_TARGETS[t][1]
        if t.lower() in _LOCALIZED_TARGETS:
            return _LOCALIZED_TARGETS[t.lower()][1]
        return t

    for pattern in (_LOCAL_OPEN_SUFFIX_RE, _LOCAL_OPEN_PREFIX_RE):
        m_loc = pattern.match(cleaned)
        if m_loc:
            resolved = _resolve_localized_open(m_loc.group(1))
            if resolved:
                return resolved

    m_lmin = _LOCAL_MIN_RE.match(cleaned)
    if m_lmin:
        tgt = _resolve_localized_target_name(m_lmin.group(1) or "")
        return [FastStep("minimize_window", {"title_query": tgt}, f"Minimize {tgt or 'active window'} instantly")]

    m_lmax = _LOCAL_MAX_RE.match(cleaned)
    if m_lmax:
        tgt = _resolve_localized_target_name(m_lmax.group(1) or "")
        return [FastStep("maximize_window", {"title_query": tgt}, f"Maximize {tgt or 'active window'} instantly")]

    m_lfoc = _LOCAL_FOCUS_RE.match(cleaned)
    if m_lfoc:
        tgt = _resolve_localized_target_name(m_lfoc.group(1))
        if tgt and len(tgt) <= 40:
            return [FastStep("focus_window", {"title_query": tgt}, f"Focus '{tgt}' window instantly")]

    return None
