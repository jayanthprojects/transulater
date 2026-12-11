import asyncio
import hashlib
import io

import edge_tts
import speech_recognition as sr
import streamlit as st
from deep_translator import GoogleTranslator

# ---------- Languages ----------
# code      = translation language code
# speech    = speech-recognition (microphone) language code
# voices    = natural neural voices (free, from Microsoft Edge TTS)
LANGUAGES = {
    "English": {
        "code": "en", "speech": "en-IN",
        "voices": {"Female": "en-IN-NeerjaNeural", "Male": "en-IN-PrabhatNeural"},
    },
    "Hindi (हिन्दी)": {
        "code": "hi", "speech": "hi-IN",
        "voices": {"Female": "hi-IN-SwaraNeural", "Male": "hi-IN-MadhurNeural"},
    },
    "Telugu (తెలుగు)": {
        "code": "te", "speech": "te-IN",
        "voices": {"Female": "te-IN-ShrutiNeural", "Male": "te-IN-MohanNeural"},
    },
    "Tamil (தமிழ்)": {
        "code": "ta", "speech": "ta-IN",
        "voices": {"Female": "ta-IN-PallaviNeural", "Male": "ta-IN-ValluvarNeural"},
    },
    "Kannada (ಕನ್ನಡ)": {
        "code": "kn", "speech": "kn-IN",
        "voices": {"Female": "kn-IN-SapnaNeural", "Male": "kn-IN-GaganNeural"},
    },
}
LANG_NAMES = list(LANGUAGES.keys())
SOURCE_OPTIONS = ["Auto Detect"] + LANG_NAMES

# ---------- Page setup ----------
st.set_page_config(page_title="Indian Language Translator", page_icon="🌐", layout="centered")
st.title("🌐 Indian Language Translator")
st.caption("English • Hindi • Telugu • Tamil • Kannada  —  type or speak, then listen")


# ---------- Translation (cached = instant repeats) ----------
@st.cache_resource
def get_translator(source: str, target: str) -> GoogleTranslator:
    return GoogleTranslator(source=source, target=target)


@st.cache_data(show_spinner=False, max_entries=1000)
def translate_text(text: str, source: str, target: str) -> str:
    translator = get_translator(source, target)
    if len(text) <= 4500:
        return translator.translate(text)
    parts, chunk = [], ""
    for line in text.split("\n"):
        if len(chunk) + len(line) + 1 > 4500:
            parts.append(translator.translate(chunk))
            chunk = ""
        chunk += line + "\n"
    if chunk.strip():
        parts.append(translator.translate(chunk))
    return "\n".join(parts)


# ---------- Text to speech (Male / Female voices) ----------
async def _tts(text: str, voice: str, rate: str) -> bytes:
    audio = bytearray()
    async for chunk in edge_tts.Communicate(text, voice, rate=rate).stream():
        if chunk["type"] == "audio":
            audio.extend(chunk["data"])
    return bytes(audio)


@st.cache_data(show_spinner=False, max_entries=500)
def text_to_speech(text: str, voice: str, rate: str) -> bytes:
    """Returns MP3 bytes. Cached so replaying the same text is instant."""
    return asyncio.run(_tts(text, voice, rate))


# ---------- Speech to text (microphone) ----------
def speech_to_text(wav_bytes: bytes, language: str) -> str:
    recognizer = sr.Recognizer()
    with sr.AudioFile(io.BytesIO(wav_bytes)) as source:
        audio = recognizer.record(source)
    return recognizer.recognize_google(audio, language=language)


# ---------- Session state ----------
defaults = {
    "src": "Auto Detect",
    "tgt": "Hindi (हिन्दी)",
    "input_text": "",
    "result": "",
    "result_lang": "",
    "last_audio_hash": "",
}
for k, v in defaults.items():
    st.session_state.setdefault(k, v)


def swap_languages():
    if st.session_state.src != "Auto Detect":
        st.session_state.src, st.session_state.tgt = st.session_state.tgt, st.session_state.src
        # Move the translation into the input box so it can be translated back
        if st.session_state.result:
            st.session_state.input_text = st.session_state.result
            st.session_state.result = ""


# ---------- Sidebar: voice settings ----------
with st.sidebar:
    st.header("🔊 Voice settings")
    gender = st.radio("Voice", ["Female", "Male"], horizontal=True)
    speed = st.slider("Speed", -50, 50, 0, step=10, format="%d%%")
    rate = f"{speed:+d}%"
    auto_play = st.checkbox("Auto-play after translating", value=True)

# ---------- Language pickers ----------
col1, col2, col3 = st.columns([5, 1, 5])
with col1:
    st.selectbox("From", SOURCE_OPTIONS, key="src")
with col2:
    st.write("")
    st.write("")
    st.button("⇄", on_click=swap_languages, help="Swap languages")
with col3:
    st.selectbox("To", LANG_NAMES, key="tgt")

# ---------- Microphone input ----------
recording = st.audio_input("🎤 Speak (or type below)")
if recording is not None:
    wav = recording.getvalue()
    audio_hash = hashlib.md5(wav).hexdigest()
    if audio_hash != st.session_state.last_audio_hash:  # only process new recordings
        st.session_state.last_audio_hash = audio_hash
        if st.session_state.src == "Auto Detect":
            st.info("Tip: choose the 'From' language for better voice recognition. Using English for now.")
            speech_lang = "en-IN"
        else:
            speech_lang = LANGUAGES[st.session_state.src]["speech"]
        try:
            with st.spinner("Listening..."):
                st.session_state.input_text = speech_to_text(wav, speech_lang)
        except sr.UnknownValueError:
            st.warning("Couldn't understand the audio. Please speak clearly and try again.")
        except Exception as e:
            st.error(f"Voice recognition failed: {e}")

# ---------- Text input ----------
text = st.text_area("Enter text", key="input_text", height=130,
                    placeholder="Type or paste text here...")
st.caption(f"{len(text)} characters")

# Listen to the input text
if text.strip() and st.session_state.src != "Auto Detect":
    if st.button("🔈 Listen to input"):
        voice = LANGUAGES[st.session_state.src]["voices"][gender]
        try:
            with st.spinner("Generating voice..."):
                st.audio(text_to_speech(text.strip(), voice, rate), format="audio/mp3")
        except Exception as e:
            st.error(f"Voice generation failed: {e}")

# ---------- Translate ----------
if st.button("Translate", type="primary", use_container_width=True):
    if not text.strip():
        st.warning("Please enter or speak some text.")
    else:
        source = "auto" if st.session_state.src == "Auto Detect" else LANGUAGES[st.session_state.src]["code"]
        target = LANGUAGES[st.session_state.tgt]["code"]
        try:
            with st.spinner("Translating..."):
                st.session_state.result = (
                    text if source == target else translate_text(text.strip(), source, target)
                )
                st.session_state.result_lang = st.session_state.tgt
        except Exception as e:
            st.error(f"Translation failed. Check your internet connection.\n\nDetails: {e}")
            st.session_state.result = ""

# ---------- Output + voice ----------
if st.session_state.result:
    st.subheader("Translation")
    st.code(st.session_state.result, language=None)  # built-in copy button

    voice = LANGUAGES[st.session_state.result_lang]["voices"][gender]
    try:
        with st.spinner(f"Generating {gender.lower()} voice..."):
            mp3 = text_to_speech(st.session_state.result, voice, rate)
        st.audio(mp3, format="audio/mp3", autoplay=auto_play)
        st.download_button("⬇️ Download audio", mp3, file_name="translation.mp3", mime="audio/mpeg")
    except Exception as e:
        st.error(f"Voice generation failed: {e}")
