import streamlit as st
import subprocess
import tempfile
import os
import sys
import platform
import zipfile
import tarfile
import shutil
import json
import yaml
import requests
import re
from pathlib import Path

GITHUB_API = "https://api.github.com/repos/tufin/oasdiff/releases/latest"
BIN_DIR = Path(__file__).parent / "bin"
BINARY_NAME = "oasdiff.exe" if platform.system() == "Windows" else "oasdiff"
BINARY_PATH = BIN_DIR / BINARY_NAME


@st.cache_data(ttl=3600, show_spinner=False)
def fetch_latest_release() -> tuple[str, list[dict]]:
    """Return (tag_name, assets_list) from the latest GitHub release."""
    resp = requests.get(GITHUB_API, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    return data["tag_name"].lstrip("v"), data["assets"]

OPERATIONS = {
    "Breaking Changes": {
        "cmd": "breaking",
        "description": "Detect breaking changes between two OpenAPI specs",
        "formats": ["text", "json", "yaml", "html"],
    },
    "Changelog": {
        "cmd": "changelog",
        "description": "Generate a human-readable changelog",
        "formats": ["text", "json", "yaml", "html"],
    },
    "Diff": {
        "cmd": "diff",
        "description": "Show the full structural diff",
        "formats": ["text", "json", "yaml", "html"],
    },
    "Summary": {
        "cmd": "summary",
        "description": "High-level summary of changes",
        "formats": ["text", "json", "yaml"],
    },
    "Flat Diff": {
        "cmd": "flat-diff",
        "description": "Flat list of all changed endpoints",
        "formats": ["text", "json", "yaml"],
    },
}


# ── Binary management ─────────────────────────────────────────────────────────

def get_download_url(assets: list[dict]) -> str | None:
    system = platform.system()
    machine = platform.machine().lower()
    arch = "arm64" if ("arm" in machine or "aarch" in machine) else "amd64"

    if system == "Darwin":
        # macOS ships a universal binary labelled darwin_all
        keywords = ["darwin_all", "darwin"]
    elif system == "Windows":
        keywords = [f"windows_{arch}"]
    else:
        keywords = [f"linux_{arch}"]

    for kw in keywords:
        for asset in assets:
            name = asset["name"].lower()
            if kw in name and name.endswith((".tar.gz", ".zip")):
                return asset["browser_download_url"]
    return None


def download_oasdiff(progress_placeholder) -> bool:
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    try:
        version, assets = fetch_latest_release()
    except Exception as e:
        progress_placeholder.error(f"Could not fetch release info from GitHub: {e}")
        return False

    url = get_download_url(assets)
    if not url:
        progress_placeholder.error(
            f"No matching binary found for {platform.system()}/{platform.machine()} "
            "in the latest release assets."
        )
        return False

    progress_placeholder.info(f"Downloading oasdiff v{version} from {url}…")
    try:
        resp = requests.get(url, stream=True, timeout=120)
        resp.raise_for_status()
        suffix = ".zip" if url.endswith(".zip") else ".tar.gz"
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            for chunk in resp.iter_content(chunk_size=8192):
                tmp.write(chunk)
            tmp_path = tmp.name

        if suffix == ".zip":
            with zipfile.ZipFile(tmp_path) as zf:
                for member in zf.namelist():
                    if member.lower().endswith("oasdiff.exe") or member.lower().endswith("oasdiff"):
                        zf.extract(member, BIN_DIR)
                        extracted = BIN_DIR / member
                        extracted.rename(BINARY_PATH)
                        break
        else:
            with tarfile.open(tmp_path, "r:gz") as tf:
                for member in tf.getmembers():
                    name = member.name.lower()
                    if name.endswith("oasdiff") or name.endswith("oasdiff.exe"):
                        f = tf.extractfile(member)
                        with open(BINARY_PATH, "wb") as out:
                            out.write(f.read())
                        break

        os.unlink(tmp_path)
        if platform.system() != "Windows":
            os.chmod(BINARY_PATH, 0o755)
        progress_placeholder.success(f"oasdiff v{version} ready.")
        return True
    except Exception as e:
        progress_placeholder.error(f"Download failed: {e}")
        return False


def ensure_binary() -> bool:
    if BINARY_PATH.exists():
        return True
    placeholder = st.empty()
    return download_oasdiff(placeholder)


# ── Spec helpers ──────────────────────────────────────────────────────────────

def save_spec(content: str | bytes, suffix: str) -> str:
    with tempfile.NamedTemporaryFile(
        mode="wb" if isinstance(content, bytes) else "w",
        suffix=suffix,
        delete=False,
        encoding=None if isinstance(content, bytes) else "utf-8",
    ) as f:
        f.write(content)
        return f.name


def fetch_url(url: str) -> tuple[str | None, str | None]:
    try:
        r = requests.get(url, timeout=30)
        r.raise_for_status()
        suffix = ".json" if "json" in r.headers.get("Content-Type", "") else ".yaml"
        return r.text, suffix
    except Exception as e:
        return None, str(e)


def detect_suffix(text: str) -> str:
    stripped = text.strip()
    return ".json" if stripped.startswith("{") or stripped.startswith("[") else ".yaml"


def validate_spec(text: str) -> str | None:
    """Return error string or None if valid."""
    try:
        if text.strip().startswith("{"):
            json.loads(text)
        else:
            yaml.safe_load(text)
        return None
    except Exception as e:
        return str(e)


# ── Run oasdiff ───────────────────────────────────────────────────────────────

def run_oasdiff(
    operation: str,
    base_path: str,
    revision_path: str,
    output_format: str,
    extra_flags: list[str],
) -> tuple[str, str, int]:
    cmd = [
        str(BINARY_PATH),
        operation,
        base_path,
        revision_path,
        f"--format={output_format}",
        *extra_flags,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    return result.stdout, result.stderr, result.returncode


# ── Rendering ─────────────────────────────────────────────────────────────────

def render_output(output: str, fmt: str, operation: str):
    if not output.strip():
        st.success("No differences found — specs are identical for this operation.")
        return

    if fmt == "json":
        try:
            data = json.loads(output)
            st.json(data)
        except json.JSONDecodeError:
            st.code(output, language="json")
    elif fmt == "yaml":
        st.code(output, language="yaml")
    elif fmt == "html":
        st.components.v1.html(output, height=600, scrolling=True)
    else:
        # text — apply colour hints for breaking/non-breaking lines
        if operation in ("breaking", "changelog"):
            lines = output.splitlines()
            formatted = []
            for line in lines:
                if re.search(r"\b(breaking|error|BREAKING)\b", line, re.I):
                    formatted.append(f":red[{line}]")
                elif re.search(r"\b(warning|deprecated)\b", line, re.I):
                    formatted.append(f":orange[{line}]")
                elif re.search(r"\b(added|new)\b", line, re.I):
                    formatted.append(f":green[{line}]")
                else:
                    formatted.append(line)
            st.markdown("\n".join(formatted))
        else:
            st.code(output, language="text")


# ── Spec input widget ─────────────────────────────────────────────────────────

def spec_input(label: str, key: str) -> tuple[str | None, str]:
    """Returns (file_path_or_None, suffix)."""
    tab_upload, tab_url, tab_paste = st.tabs(["Upload file", "URL", "Paste"])

    path, suffix = None, ".yaml"

    with tab_upload:
        uploaded = st.file_uploader(
            f"Upload {label} spec (JSON or YAML)",
            type=["json", "yaml", "yml"],
            key=f"upload_{key}",
        )
        if uploaded:
            content = uploaded.read()
            suffix = Path(uploaded.name).suffix or ".yaml"
            path = save_spec(content, suffix)
            st.success(f"Loaded: {uploaded.name}")

    with tab_url:
        url = st.text_input(f"{label} spec URL", key=f"url_{key}", placeholder="https://…/openapi.yaml")
        if url:
            text, err = fetch_url(url)
            if text:
                suffix = detect_suffix(text)
                path = save_spec(text, suffix)
                st.success(f"Fetched {len(text):,} bytes from URL.")
            else:
                st.error(f"Failed to fetch: {err}")

    with tab_paste:
        pasted = st.text_area(
            f"Paste {label} spec (JSON or YAML)",
            height=200,
            key=f"paste_{key}",
            placeholder='openapi: "3.0.0"\ninfo:\n  title: My API\n  version: "1.0"',
        )
        if pasted:
            err = validate_spec(pasted)
            if err:
                st.error(f"Invalid spec: {err}")
            else:
                suffix = detect_suffix(pasted)
                path = save_spec(pasted, suffix)
                st.success("Spec parsed successfully.")

    return path, suffix


# ── Page layout ───────────────────────────────────────────────────────────────

st.set_page_config(
    page_title="oasdiff — OpenAPI Difference Tool",
    page_icon="🔍",
    layout="wide",
)

st.title("🔍 OpenAPI Diff Tool")
st.caption(
    "Powered by [tufin/oasdiff](https://github.com/tufin/oasdiff) · "
    f"v{fetch_latest_release()[0]}" if not BINARY_PATH.exists() else ""
)

# ── Sidebar ───────────────────────────────────────────────────────────────────
with st.sidebar:
    st.header("⚙️ Settings")

    op_label = st.selectbox("Operation", list(OPERATIONS.keys()))
    op = OPERATIONS[op_label]

    st.caption(op["description"])

    fmt = st.selectbox("Output format", op["formats"])

    st.divider()
    st.subheader("Extra flags")

    warn_on_break = st.checkbox("--warn-ignore (suppress specific warnings)", value=False)
    deprecation_days = st.number_input(
        "Deprecation days (0 = off)", min_value=0, max_value=365, value=0
    )
    include_path_params = st.checkbox("Include path params in flat-diff", value=False)
    st.divider()

    if st.button("⬇️ Re-download oasdiff binary"):
        BINARY_PATH.unlink(missing_ok=True)
        placeholder = st.empty()
        download_oasdiff(placeholder)

    st.divider()
    st.caption(f"Binary: `{BINARY_PATH}`")
    st.caption(f"Exists: {'✅' if BINARY_PATH.exists() else '❌'}")

# ── Main columns ──────────────────────────────────────────────────────────────
col_base, col_rev = st.columns(2)

with col_base:
    st.subheader("Base spec (old / source of truth)")
    base_path, _ = spec_input("Base", "base")

with col_rev:
    st.subheader("Revision spec (new / changed)")
    rev_path, _ = spec_input("Revision", "rev")

st.divider()

run_btn = st.button("▶ Run oasdiff", type="primary", use_container_width=True)

if run_btn:
    if not base_path:
        st.error("Please provide a Base spec.")
        st.stop()
    if not rev_path:
        st.error("Please provide a Revision spec.")
        st.stop()

    if not ensure_binary():
        st.error("oasdiff binary is unavailable. Check the sidebar to re-download.")
        st.stop()

    extra: list[str] = []
    if deprecation_days > 0:
        extra += ["--deprecation-days", str(deprecation_days)]
    if include_path_params and op["cmd"] == "flat-diff":
        extra.append("--include-path-params")

    with st.spinner(f"Running `oasdiff {op['cmd']}`…"):
        stdout, stderr, rc = run_oasdiff(op["cmd"], base_path, rev_path, fmt, extra)

    # Clean up temp files
    for p in (base_path, rev_path):
        try:
            os.unlink(p)
        except OSError:
            pass

    st.subheader(f"Results — {op_label}")

    if stderr:
        with st.expander("⚠️ Stderr / warnings", expanded=rc != 0):
            st.code(stderr, language="text")

    if rc not in (0, 1):
        st.error(f"oasdiff exited with code {rc}. Check stderr above.")
    else:
        if rc == 1 and op["cmd"] == "breaking":
            st.warning("Breaking changes detected.")
        render_output(stdout, fmt, op["cmd"])

        # Download button
        if stdout.strip():
            ext = fmt if fmt != "text" else "txt"
            st.download_button(
                label=f"⬇️ Download output (.{ext})",
                data=stdout,
                file_name=f"oasdiff_{op['cmd']}.{ext}",
                mime="text/plain",
            )

# ── Footer ────────────────────────────────────────────────────────────────────
st.divider()
st.caption(
    "oasdiff is an open-source tool by [Tufin](https://www.tufin.com/). "
    "This Streamlit wrapper downloads the official binary from GitHub Releases."
)
