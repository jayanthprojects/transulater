import streamlit as st
from deep_translator import GoogleTranslator

# ---------- Languages ----------
LANGUAGES = {
    "English": "en",
    "Hindi (हिन्दी)": "hi",
    "Telugu (తెలుగు)": "te",
    "Tamil (தமிழ்)": "ta",
    "Kannada (ಕನ್ನಡ)": "kn",
}
SOURCE_OPTIONS = ["Auto Detect"] + list(LANGUAGES.keys())

# ---------- Page setup ----------
st.set_page_config(page_title="Indian Language Translator", page_icon="🌐", layout="centered")
st.title("🌐 Indian Language Translator")
st.caption("English • Hindi • Telugu • Tamil • Kannada")


# ---------- Fast translation with caching ----------
# Same text + same languages = instant answer from cache (no internet call).
@st.cache_resource
def get_translator(source: str, target: str) -> GoogleTranslator:
    """Create the translator once per language pair and reuse it."""
    return GoogleTranslator(source=source, target=target)


@st.cache_data(show_spinner=False, max_entries=1000)
def translate_text(text: str, source: str, target: str) -> str:
    """Translate text. Results are cached so repeats are instant."""
    translator = get_translator(source, target)
    # Google accepts up to ~5000 characters per request; split longer text.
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


# ---------- Session state for swapping ----------
if "src" not in st.session_state:
    st.session_state.src = "Auto Detect"
if "tgt" not in st.session_state:
    st.session_state.tgt = "Hindi (हिन्दी)"


def swap_languages():
    if st.session_state.src != "Auto Detect":
        st.session_state.src, st.session_state.tgt = st.session_state.tgt, st.session_state.src


# ---------- Language pickers ----------
col1, col2, col3 = st.columns([5, 1, 5])
with col1:
    st.selectbox("From", SOURCE_OPTIONS, key="src")
with col2:
    st.write("")
    st.write("")
    st.button("⇄", on_click=swap_languages, help="Swap languages")
with col3:
    st.selectbox("To", list(LANGUAGES.keys()), key="tgt")

# ---------- Input ----------
text = st.text_area("Enter text", height=150, placeholder="Type or paste text here...")
st.caption(f"{len(text)} characters")

# ---------- Translate ----------
if st.button("Translate", type="primary", use_container_width=True):
    if not text.strip():
        st.warning("Please enter some text.")
    else:
        source = "auto" if st.session_state.src == "Auto Detect" else LANGUAGES[st.session_state.src]
        target = LANGUAGES[st.session_state.tgt]

        if source == target:
            st.info("Source and target languages are the same.")
            result = text
        else:
            try:
                with st.spinner("Translating..."):
                    result = translate_text(text.strip(), source, target)
            except Exception as e:
                st.error(f"Translation failed. Check your internet connection.\n\nDetails: {e}")
                result = None

        if result:
            st.subheader("Translation")
            st.code(result, language=None)  # has a built-in copy button
