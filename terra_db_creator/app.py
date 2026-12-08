"""
Create Seq Data Table — Streamlit app

Reimplements the logic of app_create_seq_data_bs.ps1 + create_seq_data_table.py.

Takes an Illumina SampleSheet (.csv, with a [Cloud_Data] section containing
Sample_ID / ProjectName) and produces the TSV table ready to import as a
"seq_data" entity table into Terra.
"""

import csv
import datetime as dt
import io
import os
import re
import tempfile

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

# --------------------------------------------------------------------------
# Config & constants (carried over as-is from create_seq_data_table.py)
# --------------------------------------------------------------------------

st.set_page_config(page_title="Create Seq Data Table", page_icon="🧬", layout="wide")

SPECIES = {
    "SH": "Salmonella",
    "SO": "Salmonella",
    "LC": "Listeria monocytogenes",
    "LF": "Listeria monocytogenes",
    "SG": "Shigella",
    "CA": "Campylobacter",
    "VIB": "Vibrio",
    "V": "Vibrio",
    "EC": "Escherichia coli",
    "F-EC": "Escherichia coli",
    "SA": "Staphylococcus aureus",
    "BP": "Bordetella pertussis",
    "ST": "Streptococcus",
    "SP": "Streptococcus pneumoniae",
    "LG": "Legionella pneumophila",
    "LW": "Legionella pneumophila",
    "CB": "Corynebacterium diphtheriae",
    "HI": "Haemophilus influenzae",
    "NM": "Neisseria meningitidis",
    "M": "Neisseria meningitidis",
}
SPECIES_KEYS_SORTED = sorted(SPECIES.keys(), key=len, reverse=True)

FACILITY_OPTIONS = ["MOH-JLM", "GGA", "Plasmidsaurus", "Tel-Aviv", "Guivat-Ram"]
PLATFORM_OPTIONS = ["NextSeq_2000", "NovaSeq", "MiSeq"]

# --------------------------------------------------------------------------
# Styling — genomics-inspired teal/navy theme
# --------------------------------------------------------------------------

CUSTOM_CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Space+Grotesk:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;600&display=swap');

html, body, [class*="css"]  {
    font-family: 'Space Grotesk', sans-serif;
}
code, pre, .stCode, [data-testid="stMetricValue"] {
    font-family: 'JetBrains Mono', monospace !important;
}

:root {
    --seq-navy: #0b1f2a;
    --seq-teal: #0d9488;
    --seq-teal-deep: #0f766e;
    --seq-teal-soft: #ccfbf1;
    --seq-border: #d7ece8;
    --seq-bg: #f6faf9;
}

.stApp {
    background:
        radial-gradient(circle at 15% 0%, rgba(13, 148, 136, 0.06), transparent 45%),
        radial-gradient(circle at 85% 10%, rgba(13, 148, 136, 0.05), transparent 40%),
        var(--seq-bg);
}

.seq-hero {
    padding: 1.6rem 1.8rem;
    border-radius: 14px;
    background: linear-gradient(135deg, #ffffff 0%, #eafbf7 100%);
    border: 1px solid var(--seq-border);
    box-shadow: 0 1px 3px rgba(11, 31, 42, 0.06);
    margin-bottom: 1.4rem;
}
.seq-hero h1 {
    font-size: 1.7rem;
    font-weight: 700;
    color: var(--seq-navy);
    margin: 0 0 0.3rem 0;
    letter-spacing: -0.02em;
}
.seq-hero p {
    color: #4b6b66;
    font-size: 0.95rem;
    margin: 0;
}
.seq-hero code {
    background: var(--seq-teal-soft);
    color: var(--seq-teal-deep);
    padding: 0.1rem 0.4rem;
    border-radius: 4px;
    font-size: 0.85rem;
}

.seq-step {
    display: inline-flex;
    align-items: center;
    gap: 0.5rem;
    font-family: 'JetBrains Mono', monospace;
    font-size: 0.78rem;
    letter-spacing: 0.06em;
    color: var(--seq-teal-deep);
    text-transform: uppercase;
    border: 1px solid var(--seq-border);
    padding: 0.25rem 0.7rem;
    border-radius: 999px;
    margin-bottom: 0.6rem;
    background: var(--seq-teal-soft);
}

[data-testid="stMetric"] {
    background: #ffffff;
    border: 1px solid var(--seq-border);
    border-radius: 10px;
    padding: 0.8rem 1rem;
    box-shadow: 0 1px 2px rgba(11, 31, 42, 0.04);
}

[data-testid="stFileUploaderDropzone"] {
    border: 1px dashed var(--seq-teal) !important;
    border-radius: 12px !important;
    background: #ffffff !important;
}

.stButton > button, .stDownloadButton > button {
    background: linear-gradient(135deg, var(--seq-teal), var(--seq-teal-deep));
    color: #ffffff;
    font-weight: 600;
    border: none;
    border-radius: 8px;
}
.stDownloadButton > button:hover, .stButton > button:hover {
    background: linear-gradient(135deg, var(--seq-teal-deep), var(--seq-teal));
    color: #ffffff;
}

section[data-testid="stSidebar"] {
    background: #ffffff;
    border-right: 1px solid var(--seq-border);
}
section[data-testid="stSidebar"] h2 {
    color: var(--seq-navy) !important;
}
</style>
"""

st.markdown(CUSTOM_CSS, unsafe_allow_html=True)


# --------------------------------------------------------------------------
# Species / FASTQ helpers (same logic as the standalone tkinter script)
# --------------------------------------------------------------------------

def normalize_db_name(name: str) -> str:
    """'tmp' -> 'tmp_id' ; 'tmp_id' -> 'tmp_id' ; empty -> 'tmp_id'."""
    name = (name or "").strip() or "tmp"
    return name if name.endswith("_id") else f"{name}_id"


def find_species_part(name: str):
    """
    Look for a known species prefix in ANY underscore-separated part of the
    name (HGT234_rerurn_SA123 -> ("SA123", "Staphylococcus aureus")).
    Longest prefixes first (F-EC before EC, VIB before V). A strong match
    (prefix followed by a digit or '-') is tried before a weak one (plain
    startswith). Never raises. Returns ("", "") when nothing is found.
    """
    try:
        parts = [p for p in str(name).strip().split("_") if p]
        for strong in (True, False):
            for part in parts:
                up = part.upper()
                for key in SPECIES_KEYS_SORTED:
                    if not up.startswith(key):
                        continue
                    rest = up[len(key):]
                    if strong and not (rest[:1].isdigit() or rest[:1] == "-"):
                        continue
                    return part, SPECIES[key]
    except Exception:
        pass
    return "", ""


def fetch_specie_name(sample_id: str) -> str:
    """Species for a sample name, "" if unknown (never raises)."""
    return find_species_part(sample_id)[1]


FASTQ_RE = re.compile(r"^(.+?)_R([12])(?:_001)?\.f(?:ast)?q\.gz$", re.IGNORECASE)
FASTQ_TOKEN_RE = re.compile(r"[^\s\"'<>|,;]+\.f(?:ast)?q\.gz", re.IGNORECASE)


def parse_fastq_filename(filename: str):
    """(sample_name, read_number, species) or None if not an R1/R2 FASTQ."""
    match = FASTQ_RE.match(os.path.basename(filename))
    if not match:
        return None
    prefix, read_number = match.group(1), int(match.group(2))
    part, species = find_species_part(prefix)
    return (part or prefix), read_number, species


def names_from_text(text: str):
    """Extract FASTQ file names from pasted text (names, paths, ls output...)."""
    return [
        {"name": re.split(r"[\\/]", token)[-1], "size": None}
        for token in FASTQ_TOKEN_RE.findall(text or "")
    ]


def merge_files(*lists):
    """Merge file lists by name, keeping a known size when there is one."""
    merged = {}
    for lst in lists:
        for f in lst or []:
            name = (f or {}).get("name")
            if not name:
                continue
            if name not in merged or (merged[name]["size"] is None and f.get("size") is not None):
                merged[name] = {"name": name, "size": f.get("size")}
    return list(merged.values())


# --------------------------------------------------------------------------
# BaseSpace (SampleSheet) flow
# --------------------------------------------------------------------------

def generate_columns(db_name: str):
    return [
        f"entity:{db_name}",
        "species",
        "bs_samplename",
        "run_name",
        "wgs_facility",
        "platform",
        "wgs_sending_date",
        "run_date",
    ]


def parse_samplesheet(raw_text: str):
    """
    Same logic as create_bs_fetcher_table():
    - locate the [Cloud_Data] section
    - read the Sample_ID / ProjectName columns
    - return (rows, warnings)
    """
    lines = raw_text.splitlines()
    start_idx = next((i for i, line in enumerate(lines) if "[Cloud_Data]" in line), None)
    if start_idx is None:
        raise ValueError(
            "Could not find a [Cloud_Data] section in this file. "
            "Is this a full Illumina SampleSheet (including the Cloud_Data section)?"
        )

    table_lines = [line.strip() for line in lines[start_idx + 1:] if line.strip()]
    if not table_lines:
        raise ValueError("No data found after [Cloud_Data].")

    reader = csv.reader(table_lines)
    headers = next(reader, None)
    if not headers or "Sample_ID" not in headers or "ProjectName" not in headers:
        raise ValueError("Missing 'Sample_ID' and/or 'ProjectName' column under [Cloud_Data].")

    sample_id_idx = headers.index("Sample_ID")
    project_name_idx = headers.index("ProjectName")

    rows = []
    warnings = []
    for row in reader:
        if len(row) <= max(sample_id_idx, project_name_idx):
            warnings.append(f"Skipped malformed row: {row}")
            continue
        sample = row[sample_id_idx].strip()
        project_name = row[project_name_idx].strip()
        if not sample:
            continue
        specie_name = fetch_specie_name(sample)
        if not specie_name:
            warnings.append(f"Species left empty for sample '{sample}' (no known prefix found)")
        rows.append(
            {
                "sample": sample,
                "species": specie_name,
                "project_name": project_name,
            }
        )

    if not rows:
        raise ValueError("No valid sample rows found under [Cloud_Data].")

    return rows, warnings


def build_output_df(rows, db_name, facility, platform, sending_date, run_date):
    cols = generate_columns(db_name)
    data = [
        [
            r["sample"],
            r["species"],
            r["sample"],
            r["project_name"],
            facility,
            platform,
            sending_date,
            run_date,
        ]
        for r in rows
    ]
    return pd.DataFrame(data, columns=cols)


# --------------------------------------------------------------------------
# Local directory (FASTQ file names) flow
# --------------------------------------------------------------------------

def build_local_df(files, run_name, db_name, facility, platform, sending_date, run_date):
    """
    One row per sample from FASTQ file names (+ sizes when known).
    Never stops on a per-sample problem: whatever can't be determined
    (species, missing R1/R2, size) is left empty and a warning is returned.
    Returns (df, warnings, n_incomplete_pairs, n_empty_species).
    """
    warnings = []
    samples = {}

    for f in files:
        parsed = parse_fastq_filename(f["name"])
        if parsed is None:
            warnings.append(f"Skipped (not an R1/R2 FASTQ): {f['name']}")
            continue
        sample, read_number, species = parsed
        entry = samples.setdefault(sample, {"species": species, "reads": {}})
        key = f"R{read_number}"
        if key in entry["reads"]:
            warnings.append(f"Duplicate {key} for sample {sample}, kept the first: {f['name']} ignored")
            continue
        entry["reads"][key] = f

    columns = [
        f"entity:{db_name}",
        "species",
        "read1",
        "read1_file_size_mb",
        "read2",
        "read2_file_size_mb",
        "bs_samplename",
        "run_name",
        "wgs_facility",
        "platform",
        "wgs_sending_date",
        "run_date",
    ]

    def read_info(f):
        if not f:
            return "", ""
        size = f.get("size")
        return f["name"], (round(size / 1_000_000, 2) if size is not None else "")

    rows = []
    incomplete = 0
    empty_species = 0

    for sample in sorted(samples):
        entry = samples[sample]
        reads = entry["reads"]
        for key in ("R1", "R2"):
            if key not in reads:
                warnings.append(f"Missing {key} for sample: {sample}")
        if len(reads) < 2:
            incomplete += 1
        if not entry["species"]:
            empty_species += 1
            warnings.append(f"Species left empty for sample: {sample}")

        read1, read1_size = read_info(reads.get("R1"))
        read2, read2_size = read_info(reads.get("R2"))
        rows.append(
            [
                sample,
                entry["species"],
                read1,
                read1_size,
                read2,
                read2_size,
                sample,
                run_name,
                facility,
                platform,
                sending_date,
                run_date,
            ]
        )

    return pd.DataFrame(rows, columns=columns), warnings, incomplete, empty_species


# Tiny browser-side file picker: reads ONLY file names and sizes (nothing is
# uploaded) and hands them back to Streamlit. Written to a temp folder at
# start-up so the app stays a single file.
PICKER_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><style>
  body { margin: 0; padding: 4px; font-family: 'Space Grotesk', system-ui, -apple-system, sans-serif; }
  .row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; padding: 2px; }
  button { background: linear-gradient(135deg, #0d9488, #0f766e); color: #fff; border: 0;
           border-radius: 8px; padding: 0.55rem 1rem; font-weight: 600; font-size: 14px; cursor: pointer; }
  button.secondary { background: #fff; color: #0f766e; border: 1px solid #0d9488; }
  button:hover { filter: brightness(1.08); }
  #info { color: #4b6b66; font-size: 13px; }
</style></head><body>
<div id="wrap" class="row">
  <button id="pick">Select FASTQ files</button>
  <button id="folder" class="secondary">Select a folder</button>
  <span id="info">Nothing is uploaded - only file names and sizes are read.</span>
</div>
<input id="f1" type="file" multiple accept=".gz,.fastq,.fq" hidden>
<input id="f2" type="file" webkitdirectory multiple hidden>
<script>
  function send(type, extra) {
    window.parent.postMessage(Object.assign({isStreamlitMessage: true, type: type}, extra), "*");
  }
  // Measure the container itself (document.scrollHeight is 0 in a fresh, empty iframe),
  // and keep the frame height in sync when the layout changes.
  function setHeight() {
    var h = Math.ceil(document.getElementById("wrap").getBoundingClientRect().height) + 14;
    send("streamlit:setFrameHeight", {height: Math.max(h, 56)});
  }
  var info = document.getElementById("info");
  function handle(ev) {
    var all = Array.from(ev.target.files || []);
    var files = all.filter(function (f) { return /\\.f(ast)?q\\.gz$/i.test(f.name); })
                   .map(function (f) { return {name: f.name, size: f.size}; });
    var ignored = all.length - files.length;
    info.textContent = files.length + " FASTQ file(s) selected" +
      (ignored > 0 ? " (" + ignored + " other file(s) ignored)" : "") + " - nothing was uploaded.";
    send("streamlit:setComponentValue", {value: files, dataType: "json"});
    setHeight();
  }
  document.getElementById("pick").onclick = function () { document.getElementById("f1").click(); };
  document.getElementById("folder").onclick = function () { document.getElementById("f2").click(); };
  document.getElementById("f1").addEventListener("change", handle);
  document.getElementById("f2").addEventListener("change", handle);
  send("streamlit:componentReady", {apiVersion: 1});
  setHeight();
  window.addEventListener("resize", setHeight);
  if (window.ResizeObserver) { new ResizeObserver(setHeight).observe(document.getElementById("wrap")); }
  if (document.fonts && document.fonts.ready) { document.fonts.ready.then(setHeight); }
  window.addEventListener("message", function (e) {
    if (e.data && e.data.type === "streamlit:render") { setHeight(); }
  });
  setTimeout(setHeight, 150);
  setTimeout(setHeight, 600);
</script></body></html>
"""


@st.cache_resource
def get_picker():
    comp_dir = os.path.join(tempfile.gettempdir(), "seq_table_local_picker")
    os.makedirs(comp_dir, exist_ok=True)
    with open(os.path.join(comp_dir, "index.html"), "w", encoding="utf-8") as fh:
        fh.write(PICKER_HTML)
    return components.declare_component("local_fastq_picker", path=comp_dir)


# --------------------------------------------------------------------------
# UI
# --------------------------------------------------------------------------

def step(label: str):
    st.markdown(f'<div class="seq-step">{label}</div>', unsafe_allow_html=True)


def render_result(df, warnings, metrics, file_prefix, kind):
    """Metrics + table + download button, shared by both flows."""
    step("Step 3 · Result")
    cols = st.columns(len(metrics))
    for col, (label, value) in zip(cols, metrics):
        col.metric(label, value)

    if warnings:
        with st.expander(f"⚠️ {len(warnings)} warning(s)", expanded=False):
            for w in warnings:
                st.write("- " + w)

    st.dataframe(df, use_container_width=True, hide_index=True)

    safe_prefix = re.sub(r"[^\w.-]+", "_", file_prefix or "").strip("_") or "run"
    timestamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    output_filename = f"{safe_prefix}_{kind}_transfer__{timestamp}.tsv"

    tsv_buffer = io.StringIO()
    df.to_csv(tsv_buffer, sep="\t", index=False)

    step("Step 4 · Download")
    st.download_button(
        label=f"⬇️  Download {output_filename}",
        data=tsv_buffer.getvalue(),
        file_name=output_filename,
        mime="text/tab-separated-values",
    )


st.markdown(
    """
    <div class="seq-hero">
        <h1>🧬 Create Seq Data Table</h1>
        <p>Builds a <code>seq_data</code> entity table ready to import into Terra, either from a
        BaseSpace Illumina SampleSheet or from FASTQ files in a local directory.</p>
    </div>
    """,
    unsafe_allow_html=True,
)

with st.sidebar:
    st.header("Parameters")

    table_name = st.text_input(
        "Table name",
        value="tmp",
        help='Terra entity column will be "entity:<name>_id" (e.g. tmp -> entity:tmp_id).',
    )
    db_name = normalize_db_name(table_name)
    st.caption(f"Entity column: `entity:{db_name}`")

    facility_choice = st.selectbox("WGS facility", FACILITY_OPTIONS + ["Other..."], index=0)
    if facility_choice == "Other...":
        facility = st.text_input("Custom facility", value="")
    else:
        facility = facility_choice

    platform_choice = st.selectbox("Platform", PLATFORM_OPTIONS + ["Other..."], index=0)
    if platform_choice == "Other...":
        platform = st.text_input("Custom platform", value="")
    else:
        platform = platform_choice

    sending_date = st.date_input("Sending date", value=dt.date.today())
    run_date = st.date_input("Run date", value=dt.date.today())

sending_date_str = sending_date.strftime("%Y-%m-%d")
run_date_str = run_date.strftime("%Y-%m-%d")

step("Step 1 · Reads source")
source = st.radio(
    "Where are the reads?",
    ["BaseSpace", "Local directory"],
    horizontal=True,
    label_visibility="collapsed",
)

if source == "BaseSpace":
    step("Step 2 · Upload SampleSheet")
    uploaded_file = st.file_uploader(
        "Illumina SampleSheet (.csv) — must contain a [Cloud_Data] section",
        type=["csv"],
    )

    if uploaded_file is None:
        st.info("Upload a SampleSheet to generate the table.")
    else:
        raw_text = uploaded_file.read().decode("utf-8", errors="replace")
        try:
            rows, warnings = parse_samplesheet(raw_text)
        except ValueError as e:
            st.error(str(e))
            st.stop()

        df = build_output_df(rows, db_name, facility, platform, sending_date_str, run_date_str)
        project_name = df["run_name"].iloc[-1] if not df.empty else "output"
        render_result(
            df,
            warnings,
            [
                ("Samples", len(df)),
                ("Project(s) (run_name)", df["run_name"].nunique()),
                ("Empty species", sum(1 for r in rows if not r["species"])),
            ],
            file_prefix=project_name,
            kind="bs",
        )

else:
    step("Step 2 · Select FASTQ files")
    st.caption("Nothing is uploaded: only the file names and sizes are read, right in your browser.")

    run_name = st.text_input("Run name", value="", placeholder="e.g. N_029")

    picked = get_picker()(key="local_files", default=[])

    with st.expander("…or paste file names / paths instead"):
        pasted = st.text_area(
            "One per line (full paths, `ls` output… anything containing the .fastq.gz names)",
            height=140,
            placeholder="HGT234_rerurn_SA123_R1.fastq.gz\nHGT234_rerurn_SA123_R2.fastq.gz",
        )

    files = merge_files(picked if isinstance(picked, list) else [], names_from_text(pasted))

    if not files:
        st.info("Select your FASTQ files (or paste their names) to generate the table.")
    else:
        if not run_name.strip():
            st.warning("Run name is empty: the run_name column will be left empty.")
        df, warnings, incomplete, empty_species = build_local_df(
            files, run_name.strip(), db_name, facility, platform, sending_date_str, run_date_str
        )
        if df.empty:
            st.error("No R1/R2 FASTQ file found among the selected files.")
        else:
            render_result(
                df,
                warnings,
                [
                    ("Samples", len(df)),
                    ("Incomplete pairs", incomplete),
                    ("Empty species", empty_species),
                ],
                file_prefix=run_name.strip(),
                kind="local",
            )

with st.expander("ℹ️ Species mapping (recognized prefixes)"):
    st.table(
        pd.DataFrame(
            [{"Prefix": k, "Species": v} for k, v in SPECIES.items()]
        )
    )
