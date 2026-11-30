from app.languages import CODES, LANGUAGES, NAMES, SPEECH_LANGS


def test_there_are_65_languages_with_unique_names_and_codes():
    assert len(LANGUAGES) == 65
    assert len(set(NAMES)) == 65
    assert len({lang.code for lang in LANGUAGES}) == 65


def test_every_language_has_a_translate_code_and_a_native_name():
    assert all(CODES[name] for name in NAMES)
    assert all(lang.native for lang in LANGUAGES)


def test_rtl_scripts_are_flagged():
    rtl = {lang.name for lang in LANGUAGES if lang.rtl}
    assert rtl == {"Urdu", "Arabic", "Hebrew", "Persian"}


def test_speech_languages_start_with_english_and_have_no_duplicates():
    assert SPEECH_LANGS[0] == "en-IN"
    assert len(SPEECH_LANGS) == len(set(SPEECH_LANGS))
    assert {"hi-IN", "bn-IN", "nb-NO", "fil-PH", "cmn-TW"} <= set(SPEECH_LANGS)


def test_languages_google_has_no_voice_for_are_left_out_of_speech():
    no_voice = {lang.name for lang in LANGUAGES if lang.tts is None}
    assert len(no_voice) == 17
    assert {"Odia", "Assamese", "Nepali", "Sinhala", "Zulu"} <= no_voice
