import asyncio
import hashlib
import io
import os
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache

import docx
import edge_tts
import imageio_ffmpeg
import speech_recognition as sr
import streamlit as st
from deep_translator import GoogleTranslator
from pypdf import PdfReader

# ======================================================================
# Languages and voices
# ======================================================================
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
MAX_CHARS = 4500          # Google Translate limit per request is ~5000
PARALLEL_REQUESTS = 8     # translate several pieces at the same time = faster

# ======================================================================
# Translation (fast: cached + parallel)
# ======================================================================
@lru_cache(maxsize=5000)
def _translate_piece(text: str, source: str, target: str) -> str:
    if not text.strip():
        return text
    return GoogleTranslator(source=source, target=target).translate(text) or ""


def _split_long(text: str) -> list[str]:
    """Split text into pieces under MAX_CHARS, on line / sentence boundaries."""
    if len(text) <= MAX_CHARS:
        return [text]
    pieces, current = [], ""
    for line in text.replace(". ", ".\n").split("\n"):
        if len(current) + len(line) + 1 > MAX_CHARS and current:
            pieces.append(current)
            current = ""
        current += line + "\n"
    if current.strip():
        pieces.append(current)
    return pieces


def translate_text(text: str, source: str, target: str) -> str:
    if source == target:
        return text
    pieces = _split_long(text)
    with ThreadPoolExecutor(PARALLEL_REQUESTS) as pool:
        results = pool.map(lambda p: _translate_piece(p, source, target), pieces)
    return "\n".join(r.strip() for r in results)


def translate_many(texts: list[str], source: str, target: str, progress=None) -> list[str]:
    """Translate a list of paragraphs in parallel, keeping their order."""
    out = [""] * len(texts)
    with ThreadPoolExecutor(PARALLEL_REQUESTS) as pool:
        futures = {pool.submit(translate_text, t, source, target): i
                   for i, t in enumerate(texts) if t.strip()}
        for done, fut in enumerate(futures, 1):
            out[futures[fut]] = fut.result()
            if progress:
                progress(done / len(futures))
    return out


# ======================================================================
# Text to speech (Male / Female)
# ======================================================================
async def _tts(text: str, voice: str, rate: str) -> bytes:
    audio = bytearray()
    async for chunk in edge_tts.Communicate(text, voice, rate=rate).stream():
        if chunk["type"] == "audio":
            audio.extend(chunk["data"])
    return bytes(audio)


@st.cache_data(show_spinner=False, max_entries=300)
def text_to_speech(text: str, voice: str, rate: str) -> bytes:
    """Returns MP3 bytes. Cached so the same text + voice plays instantly."""
    return asyncio.run(_tts(text, voice, rate))


# ======================================================================
# Speech to text (microphone + audio files)
# ======================================================================
def convert_to_wav(data: bytes, filename: str) -> bytes:
    """Convert any audio format (mp3, m4a, ogg...) to 16 kHz mono WAV using ffmpeg
    (ffmpeg comes bundled with the imageio-ffmpeg package — nothing extra to install)."""
    suffix = os.path.splitext(filename)[1] or ".audio"
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as src:
        src.write(data)
        src_path = src.name
    dst_path = src_path + ".wav"
    try:
        subprocess.run(
            [imageio_ffmpeg.get_ffmpeg_exe(), "-y", "-i", src_path,
             "-ac", "1", "-ar", "16000", dst_path],
            check=True, capture_output=True,
        )
        with open(dst_path, "rb") as f:
            return f.read()
    finally:
        for p in (src_path, dst_path):
            if os.path.exists(p):
                os.remove(p)


def speech_to_text(wav_bytes: bytes, language: str, progress=None) -> str:
    """Transcribe WAV audio. Long audio is cut into 45-second pieces."""
    recognizer = sr.Recognizer()
    texts = []
    with sr.AudioFile(io.BytesIO(wav_bytes)) as source:
        total = max(source.DURATION, 1)
        position = 0.0
        while position < total:
            audio = recognizer.record(source, duration=45)
            position += 45
            try:
                texts.append(recognizer.recognize_google(audio, language=language))
            except sr.UnknownValueError:
                pass  # silent / unclear piece — skip it
            if progress:
                progress(min(position / total, 1.0))
    return " ".join(texts)


# ======================================================================
# Documents
# ======================================================================
def read_document(file) -> tuple[list[str], "docx.Document | None"]:
    """Returns (list of paragraphs, original Word document if it was a .docx)."""
    name = file.name.lower()
    data = file.getvalue()
    if name.endswith(".docx"):
        document = docx.Document(io.BytesIO(data))
        return [p.text for p in _all_paragraphs(document)], document
    if name.endswith(".pdf"):
        reader = PdfReader(io.BytesIO(data))
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
        return text.split("\n"), None
    # .txt and anything else plain text
    for enc in ("utf-8", "utf-16", "latin-1"):
        try:
            return data.decode(enc).split("\n"), None
        except UnicodeDecodeError:
            continue
    return [], None


def _all_paragraphs(document):
    """All paragraphs in a Word file, including those inside tables."""
    yield from document.paragraphs
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                yield from cell.paragraphs


def build_docx(translated: list[str], original) -> bytes:
    """Create the translated Word file. If the original was .docx, keep its layout."""
    if original is not None:
        for para, new_text in zip(list(_all_paragraphs(original)), translated):
            if para.text.strip():
                for run in para.runs[1:]:
                    run.text = ""
                if para.runs:
                    para.runs[0].text = new_text   # keeps first run's font/bold/size
                else:
                    para.add_run(new_text)
        document = original
    else:
        document = docx.Document()
        for line in translated:
            document.add_paragraph(line)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


# ======================================================================
# Small UI helpers
# ======================================================================
def lang_code(name: str) -> str:
    return "auto" if name == "Auto Detect" else LANGUAGES[name]["code"]


def show_audio_output(text: str, lang_name: str, key: str, filename: str):
    """Play translated audio and offer it as an MP3 download."""
    voice = LANGUAGES[lang_name]["voices"][gender]
    try:
        with st.spinner(f"Generating {gender.lower()} voice..."):
            mp3 = text_to_speech(text, voice, rate)
        st.audio(mp3, format="audio/mp3", autoplay=auto_play)
        st.download_button("⬇️ Download translated audio (MP3)", mp3,
                           file_name=filename, mime="audio/mpeg", key=f"dl_audio_{key}")
    except Exception as e:
        st.error(f"Voice generation failed. Check your internet connection.\n\nDetails: {e}")


# ======================================================================
# Page
# ======================================================================
st.set_page_config(page_title="Indian Language Translator", page_icon="🌐", layout="centered")
st.title("🌐 Indian Language Translator")
st.caption("English • Hindi • Telugu • Tamil • Kannada — text, voice, audio files and documents")

for k, v in {"src": "Auto Detect", "tgt": "Hindi (हिन्दी)", "input_text": "",
             "text_result": None, "audio_result": None, "doc_result": None,
             "mic_hash": ""}.items():
    st.session_state.setdefault(k, v)


def swap_languages():
    if st.session_state.src != "Auto Detect":
        st.session_state.src, st.session_state.tgt = st.session_state.tgt, st.session_state.src
        if st.session_state.text_result:
            st.session_state.input_text = st.session_state.text_result["text"]
            st.session_state.text_result = None


# ---------- Sidebar: voice settings ----------
with st.sidebar:
    st.header("🔊 Voice settings")
    gender = st.radio("Voice", ["Female", "Male"], horizontal=True)
    speed = st.slider("Speed", -50, 50, 0, step=10, format="%d%%")
    rate = f"{speed:+d}%"
    auto_play = st.checkbox("Auto-play after translating", value=False)

# ---------- Language pickers (shared by all tabs) ----------
c1, c2, c3 = st.columns([5, 1, 5])
with c1:
    st.selectbox("From", SOURCE_OPTIONS, key="src")
with c2:
    st.write("")
    st.write("")
    st.button("⇄", on_click=swap_languages, help="Swap languages")
with c3:
    st.selectbox("To", LANG_NAMES, key="tgt")

tab_text, tab_audio, tab_doc = st.tabs(["✍️ Text & Voice", "🎵 Audio File", "📄 Document"])

# ======================================================================
# Tab 1: Text & microphone
# ======================================================================
with tab_text:
    recording = st.audio_input("🎤 Speak (or type below)")
    if recording is not None:
        wav = recording.getvalue()
        h = hashlib.md5(wav).hexdigest()
        if h != st.session_state.mic_hash:          # only process new recordings
            st.session_state.mic_hash = h
            speech_lang = ("en-IN" if st.session_state.src == "Auto Detect"
                           else LANGUAGES[st.session_state.src]["speech"])
            if st.session_state.src == "Auto Detect":
                st.info("Tip: choose the 'From' language for better voice recognition. Using English.")
            try:
                with st.spinner("Listening..."):
                    heard = speech_to_text(wav, speech_lang)
                if heard:
                    st.session_state.input_text = heard
                else:
                    st.warning("Couldn't understand the audio. Please try again.")
            except Exception as e:
                st.error(f"Voice recognition failed: {e}")

    text = st.text_area("Enter text", key="input_text", height=130,
                        placeholder="Type or paste text here...")
    st.caption(f"{len(text)} characters")

    if st.button("Translate", type="primary", use_container_width=True, key="btn_text"):
        if not text.strip():
            st.warning("Please enter or speak some text.")
        else:
            try:
                with st.spinner("Translating..."):
                    st.session_state.text_result = {
                        "text": translate_text(text.strip(), lang_code(st.session_state.src),
                                               lang_code(st.session_state.tgt)),
                        "lang": st.session_state.tgt,
                    }
            except Exception as e:
                st.error(f"Translation failed. Check your internet connection.\n\nDetails: {e}")

    res = st.session_state.text_result
    if res:
        st.subheader("Translation")
        st.code(res["text"], language=None)
        show_audio_output(res["text"], res["lang"], "text", "translation.mp3")

# ======================================================================
# Tab 2: Audio file
# ======================================================================
with tab_audio:
    st.write("Upload a recording. The app turns the speech into text, translates it "
             "and reads the translation aloud.")
    audio_file = st.file_uploader("Audio file",
                                  type=["mp3", "wav", "m4a", "ogg", "flac", "aac", "wma", "webm", "mp4"])
    if audio_file:
        st.audio(audio_file)
        if st.session_state.src == "Auto Detect":
            st.warning("Please choose the spoken language in 'From' above.")
        elif st.button("Transcribe & Translate", type="primary",
                       use_container_width=True, key="btn_audio"):
            try:
                with st.spinner("Preparing audio..."):
                    wav = convert_to_wav(audio_file.getvalue(), audio_file.name)
                bar = st.progress(0.0, text="Listening to the audio...")
                transcript = speech_to_text(
                    wav, LANGUAGES[st.session_state.src]["speech"],
                    progress=lambda p: bar.progress(p, text="Listening to the audio..."))
                bar.empty()
                if not transcript:
                    st.warning("No clear speech found in this file.")
                    st.session_state.audio_result = None
                else:
                    with st.spinner("Translating..."):
                        translated = translate_text(transcript, lang_code(st.session_state.src),
                                                    lang_code(st.session_state.tgt))
                    st.session_state.audio_result = {
                        "transcript": transcript, "text": translated,
                        "lang": st.session_state.tgt,
                        "name": os.path.splitext(audio_file.name)[0],
                    }
            except Exception as e:
                st.error(f"Could not process the audio file.\n\nDetails: {e}")

    res = st.session_state.audio_result
    if res:
        with st.expander("Original speech (transcript)"):
            st.write(res["transcript"])
        st.subheader("Translation")
        st.code(res["text"], language=None)
        st.download_button("⬇️ Download translated text (TXT)", res["text"].encode("utf-8"),
                           file_name=f"{res['name']}_translated.txt", key="dl_audio_txt")
        show_audio_output(res["text"], res["lang"], "audiofile", f"{res['name']}_translated.mp3")

# ======================================================================
# Tab 3: Document
# ======================================================================
with tab_doc:
    st.write("Upload a document. You get back a translated Word file, a text file "
             "and a spoken version.")
    doc_file = st.file_uploader("Document", type=["txt", "docx", "pdf"])
    if doc_file and st.button("Translate document", type="primary",
                              use_container_width=True, key="btn_doc"):
        try:
            paragraphs, original = read_document(doc_file)
            if not any(p.strip() for p in paragraphs):
                st.warning("No text found. (Scanned PDFs are images and have no text to read.)")
            else:
                bar = st.progress(0.0, text="Translating document...")
                translated = translate_many(
                    paragraphs, lang_code(st.session_state.src), lang_code(st.session_state.tgt),
                    progress=lambda p: bar.progress(p, text="Translating document..."))
                bar.empty()
                full_text = "\n".join(translated)
                st.session_state.doc_result = {
                    "text": full_text,
                    "docx": build_docx(translated, original),
                    "lang": st.session_state.tgt,
                    "name": os.path.splitext(doc_file.name)[0],
                }
        except Exception as e:
            st.error(f"Could not translate the document.\n\nDetails: {e}")

    res = st.session_state.doc_result
    if res:
        st.success("Document translated!")
        with st.expander("Preview translation", expanded=True):
            st.text(res["text"][:3000] + ("\n..." if len(res["text"]) > 3000 else ""))
        d1, d2 = st.columns(2)
        d1.download_button(
            "⬇️ Download Word (DOCX)", res["docx"], file_name=f"{res['name']}_translated.docx",
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            use_container_width=True, key="dl_docx")
        d2.download_button(
            "⬇️ Download Text (TXT)", res["text"].encode("utf-8"),
            file_name=f"{res['name']}_translated.txt", use_container_width=True, key="dl_txt")

        st.markdown("**🔊 Spoken version**")
        if st.button("Create audio of the translated document", key="btn_doc_audio"):
            st.session_state.doc_result["want_audio"] = True
        if res.get("want_audio"):
            show_audio_output(res["text"], res["lang"], "doc", f"{res['name']}_translated.mp3")
