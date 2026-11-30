"""Every language the reader can translate a story into.

Generated from the Express `config/languages.js`; keep the two in step.

name    what the API and the Groq fallback are given
native  the language's own name, shown in the picker
code    Google Cloud Translation language code
tts     Google Cloud Text-to-Speech language code, or None where Google has no voice
rtl     True for right-to-left scripts
"""

from typing import NamedTuple


class Language(NamedTuple):
    name: str
    native: str
    code: str
    tts: str | None
    rtl: bool = False


LANGUAGES: tuple[Language, ...] = (
    Language("Hindi", "हिन्दी", "hi", "hi-IN"),
    Language("Bengali", "বাংলা", "bn", "bn-IN"),
    Language("Tamil", "தமிழ்", "ta", "ta-IN"),
    Language("Telugu", "తెలుగు", "te", "te-IN"),
    Language("Marathi", "मराठी", "mr", "mr-IN"),
    Language("Gujarati", "ગુજરાતી", "gu", "gu-IN"),
    Language("Kannada", "ಕನ್ನಡ", "kn", "kn-IN"),
    Language("Malayalam", "മലയാളം", "ml", "ml-IN"),
    Language("Punjabi", "ਪੰਜਾਬੀ", "pa", "pa-IN"),
    Language("Urdu", "اردو", "ur", "ur-IN", True),
    Language("Odia", "ଓଡ଼ିଆ", "or", None),
    Language("Assamese", "অসমীয়া", "as", None),
    Language("Nepali", "नेपाली", "ne", None),
    Language("Sinhala", "සිංහල", "si", None),
    Language("Spanish", "Español", "es", "es-ES"),
    Language("French", "Français", "fr", "fr-FR"),
    Language("German", "Deutsch", "de", "de-DE"),
    Language("Italian", "Italiano", "it", "it-IT"),
    Language("Portuguese", "Português", "pt", "pt-BR"),
    Language("Dutch", "Nederlands", "nl", "nl-NL"),
    Language("Russian", "Русский", "ru", "ru-RU"),
    Language("Ukrainian", "Українська", "uk", "uk-UA"),
    Language("Polish", "Polski", "pl", "pl-PL"),
    Language("Czech", "Čeština", "cs", "cs-CZ"),
    Language("Slovak", "Slovenčina", "sk", "sk-SK"),
    Language("Romanian", "Română", "ro", "ro-RO"),
    Language("Hungarian", "Magyar", "hu", "hu-HU"),
    Language("Greek", "Ελληνικά", "el", "el-GR"),
    Language("Swedish", "Svenska", "sv", "sv-SE"),
    Language("Norwegian", "Norsk", "no", "nb-NO"),
    Language("Danish", "Dansk", "da", "da-DK"),
    Language("Finnish", "Suomi", "fi", "fi-FI"),
    Language("Bulgarian", "Български", "bg", "bg-BG"),
    Language("Serbian", "Српски", "sr", "sr-RS"),
    Language("Croatian", "Hrvatski", "hr", None),
    Language("Slovenian", "Slovenščina", "sl", "sl-SI"),
    Language("Catalan", "Català", "ca", "ca-ES"),
    Language("Icelandic", "Íslenska", "is", "is-IS"),
    Language("Latvian", "Latviešu", "lv", "lv-LV"),
    Language("Lithuanian", "Lietuvių", "lt", "lt-LT"),
    Language("Estonian", "Eesti", "et", None),
    Language("Welsh", "Cymraeg", "cy", None),
    Language("Chinese", "简体中文", "zh-CN", "cmn-CN"),
    Language("Chinese (Traditional)", "繁體中文", "zh-TW", "cmn-TW"),
    Language("Japanese", "日本語", "ja", "ja-JP"),
    Language("Korean", "한국어", "ko", "ko-KR"),
    Language("Thai", "ไทย", "th", "th-TH"),
    Language("Vietnamese", "Tiếng Việt", "vi", "vi-VN"),
    Language("Indonesian", "Bahasa Indonesia", "id", "id-ID"),
    Language("Malay", "Bahasa Melayu", "ms", "ms-MY"),
    Language("Filipino", "Filipino", "tl", "fil-PH"),
    Language("Burmese", "မြန်မာ", "my", None),
    Language("Khmer", "ខ្មែរ", "km", None),
    Language("Mongolian", "Монгол", "mn", None),
    Language("Arabic", "العربية", "ar", "ar-XA", True),
    Language("Hebrew", "עברית", "he", "he-IL", True),
    Language("Persian", "فارسی", "fa", None, True),
    Language("Turkish", "Türkçe", "tr", "tr-TR"),
    Language("Swahili", "Kiswahili", "sw", None),
    Language("Afrikaans", "Afrikaans", "af", "af-ZA"),
    Language("Amharic", "አማርኛ", "am", None),
    Language("Hausa", "Hausa", "ha", None),
    Language("Yoruba", "Yorùbá", "yo", None),
    Language("Zulu", "isiZulu", "zu", None),
    Language("Somali", "Soomaali", "so", None),
)

NAMES: tuple[str, ...] = tuple(lang.name for lang in LANGUAGES)
# Name -> Google Translate code, e.g. {"Hindi": "hi"}.
CODES: dict[str, str] = {lang.name: lang.code for lang in LANGUAGES}
# Every voice code /api/ai/speak accepts (English is read by the browser or this voice).
SPEECH_LANGS: tuple[str, ...] = (
    "en-IN",
    *dict.fromkeys(lang.tts for lang in LANGUAGES if lang.tts),
)
