"""Shared branding and workspace presentation."""

from base64 import b64encode
from pathlib import Path

import streamlit as st

from metricverity.preferences import DISPLAY


_LOGO_PATH = Path(__file__).resolve().parents[1] / "assets" / "metricverity-logo.svg"
_LOGO_URL = "data:image/svg+xml;base64," + b64encode(_LOGO_PATH.read_bytes()).decode("ascii")

STYLES = """
<style>
.stApp {
    --mv-header: #102C43;
    --mv-sidebar: #17394F;
    --mv-primary: #21858A;
    --mv-background: #F4F7FA;
    --mv-card: #FFFFFF;
    --mv-support: #8BAEC5;
    --mv-accent: #8EDCD5;
    --mv-sidebar-text: #BCD9E7;
    --mv-nav-selected: #286078;
    --mv-source-selected: #E9F5F4;
    --mv-border: #DCE4EB;
    background: var(--mv-background);
}
[data-testid="stHeader"] {
    background: transparent; color: white; z-index: 1003;
}
[data-testid="stHeader"], [data-testid="stHeader"] * { pointer-events: none !important; }
[data-testid="stHeader"] button, [data-testid="stHeader"] button * {
    color: white !important; pointer-events: auto !important;
}
[data-testid="stHeader"] button svg { fill: currentColor; }
[data-testid="stSidebarCollapseButton"] button { color: white; }
[data-testid="stSidebar"] {
    background: var(--mv-sidebar); margin-top: 3.75rem; height: calc(100dvh - 3.75rem);
}
[data-testid="stSidebarUserContent"] { padding-inline: .85rem; }
[data-testid="stSidebarUserContent"] [data-testid="stVerticalBlock"] { gap: .28rem; }
.workspace-nav-label {
    margin: 0 0 .65rem; padding: 0 .75rem;
    color: var(--mv-sidebar-text); font-weight: 700; font-size: .875rem;
}
[data-testid="stSidebar"] .stButton button {
    justify-content: flex-start; text-align: left; min-height: 2.65rem;
    padding: .5rem .7rem; gap: .65rem; border-radius: .5rem;
    background: transparent; border: 1px solid transparent; color: var(--mv-sidebar-text);
}
[data-testid="stSidebar"] .stButton button > div {
    justify-content: flex-start; width: 100%;
}
[data-testid="stSidebar"] .stButton button p { font-size: .925rem; line-height: 1.35; }
[data-testid="stSidebar"] .stButton button:hover,
[data-testid="stSidebar"] .stButton button:focus-visible { border-color: var(--mv-accent); }
[data-testid="stSidebar"] .stButton button[kind="primary"] {
    background: var(--mv-nav-selected); color: white;
}
[data-testid="stSidebar"] hr { margin-block: .65rem; border-color: var(--mv-nav-selected); }
[data-testid="stMainBlockContainer"] {
    max-width: 88rem; padding: 4.25rem clamp(.875rem, 3vw, 2.5rem) 0;
    min-height: 100%; display: flex; flex-direction: column;
}
[data-testid="stMainBlockContainer"] > [data-testid="stVerticalBlock"] { flex: 1; }
[data-testid="stMainBlockContainer"] > [data-testid="stVerticalBlock"] > :has(> .st-key-v3_footer) {
    margin-top: auto;
}
[data-testid="stMain"] h1 { font-size: clamp(1.65rem, 3.5vw, 2.35rem); line-height: 1.17; }
[data-testid="stMain"] button[kind="primary"] p,
[data-testid="stMain"] button[kind="primaryFormSubmit"] p {
    font-weight: 700; font-size: 1.2rem;
}
[data-testid="stMain"] button:focus-visible {
    outline: 2px solid var(--mv-nav-selected); outline-offset: 2px;
}
.st-key-v3_header {
    position: fixed; top: 0; inset-inline: 0; z-index: 1001;
    min-height: 3.75rem; align-items: center;
    background: var(--mv-header); color: white; padding: .375rem 3.3rem .375rem 3.15rem;
}
/* The app-owned navigation button uses the Lucide Settings glyph. */
.st-key-nav-settings button::before {
    content: "";
    width: 1rem;
    height: 1rem;
    flex: none;
    background: currentColor;
    mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.38a2 2 0 0 0-.73-2.73l-.15-.09a2 2 0 0 1-1-1.74v-.51a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z'/%3E%3Ccircle cx='12' cy='12' r='3'/%3E%3C/svg%3E") center / contain no-repeat;
}
.metricverity-brand { display: flex; align-items: center; gap: .7rem; min-width: 0; }
.metricverity-brand img { flex: 0 0 auto; width: 2.65rem; height: 2.65rem; }
.metricverity-brand strong { font-size: clamp(1.05rem, 2.5vw, 1.4rem); line-height: 1.15; }
.metricverity-brand p { margin: .12rem 0 0; color: var(--mv-sidebar-text); font-size: .875rem; }

[data-testid="stVerticalBlockBorderWrapper"], [data-testid="stMetric"],
[data-testid="stVerticalBlock"][class*="st-key-"]:is(.st-key-selected-dataset,
    .st-key-working-copy, [class*="st-key-dataset-view_"], [class*="st-key-workspace-card-"]) {
    background: var(--mv-card); border-color: var(--mv-border);
    border-radius: .75rem;
}
[data-testid="stMetricLabel"] { white-space: normal; }
[data-testid="stMetricValue"] { font-variant-numeric: tabular-nums; font-size: clamp(1.3rem, 3vw, 2rem); }
[data-testid="stCaptionContainer"] p { font-size: .9rem; }
.st-key-source-options [class*="st-key-source-option-"] { position: relative; }
.st-key-source-options .stButton button {
    min-height: 6.15rem; padding: .85rem 2.6rem 2.75rem 1rem; justify-content: flex-start;
    text-align: left; border: 1px solid var(--mv-border); border-radius: .75rem;
    background: var(--mv-card); color: var(--mv-header);
}
.st-key-source-options .stButton button > div {
    justify-content: flex-start; width: 100%;
}
.st-key-source-options .stButton button p { font-size: 1.05rem; font-weight: 700; }
.st-key-source-options .stButton button span[data-testid="stIconMaterial"] {
    color: var(--mv-primary); font-size: 1.6rem;
}
.st-key-source-options .stButton button:hover { border-color: var(--mv-primary); }
.st-key-source-options .stButton button[kind="primary"] {
    background: var(--mv-source-selected); border-color: var(--mv-primary);
}
.st-key-source-options .stButton button[kind="primary"]::after {
    content: "✓" / ""; position: absolute; top: .8rem; right: .9rem; color: var(--mv-header);
    background: var(--mv-accent); border-radius: 50%; width: 1.35rem; height: 1.35rem;
    text-align: center; font-weight: 700; line-height: 1.35rem;
}
.st-key-source-options [data-testid="stElementContainer"]:has([data-testid="stCaptionContainer"]) {
    position: absolute; max-width: calc(100% - 2rem); left: 1rem; top: 3.1rem; pointer-events: none;
}
.st-key-workspace-previous button {
    border-color: var(--mv-primary);
    color: #17696D;
}
.st-key-workspace-previous button:hover {
    border-color: var(--mv-primary);
    color: #17696D;
    background: var(--mv-source-selected);
}
.st-key-profile-metrics [data-testid="stMetric"] { height: 100%; }
.st-key-profile-mapping-actions button[kind="secondary"] {
    border-color: var(--mv-primary); color: #17696D;
}
.st-key-profile-mapping-actions button[kind="secondary"]:hover {
    background: var(--mv-source-selected);
}
.st-key-working-copy-continue button::after { content: "→" / ""; padding-left: .3em; }
.metricverity-footer {
    margin-top: .75rem; padding: .875rem; border-radius: .65rem .65rem 0 0;
    background: var(--mv-header); color: white; text-align: center; font-size: .875rem;
}
.st-key-findings-table [class*="st-key-finding-row-"] {
    border-top: 1px solid var(--mv-border); padding-block: .5rem;
}
.st-key-findings-table [data-testid="stText"] {
    white-space: pre-wrap; overflow-wrap: anywhere; max-height: 7rem; overflow: auto;
}
.st-key-findings-table [data-testid="stColumn"] { min-width: 0; }
.st-key-insights-question-actions [data-testid="stHorizontalBlock"],
.st-key-insights-report-actions [data-testid="stHorizontalBlock"],
.st-key-insights-diagnostic-controls [data-testid="stHorizontalBlock"],
.st-key-analytics-kpi-fields [data-testid="stHorizontalBlock"],
.st-key-analytics-visualization-fields [data-testid="stHorizontalBlock"],
[class*="st-key-analytics-appearance-"] [data-testid="stHorizontalBlock"] {
    display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: .55rem;
}
.st-key-insights-question-actions [data-testid="stColumn"],
.st-key-insights-report-actions [data-testid="stColumn"],
.st-key-insights-diagnostic-controls [data-testid="stColumn"],
.st-key-analytics-kpi-fields [data-testid="stColumn"],
.st-key-analytics-visualization-fields [data-testid="stColumn"],
[class*="st-key-analytics-appearance-"] [data-testid="stColumn"] { width: auto; min-width: 0; }
.st-key-analytics-dashboard-toolbar [data-testid="stHorizontalBlock"] {
    display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: .4rem;
}
.st-key-analytics-kpi-actions [data-testid="stHorizontalBlock"],
.st-key-analytics-visualization-actions [data-testid="stHorizontalBlock"] {
    display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: .4rem;
}
.st-key-analytics-dashboard-toolbar [data-testid="stColumn"],
.st-key-analytics-kpi-actions [data-testid="stColumn"],
.st-key-analytics-visualization-actions [data-testid="stColumn"] { width: auto; min-width: 0; }
[class*="st-key-workspace-card-insights-"] [data-testid="stText"] {
    white-space: pre-wrap; overflow-wrap: anywhere;
}
@media (max-width: 640px) {
    .st-key-insights-question-actions button,
    .st-key-insights-report-actions button,
    .st-key-analytics-dashboard-toolbar button,
    .st-key-analytics-kpi-actions button,
    .st-key-analytics-visualization-actions button { padding-inline: .3rem; }
    .st-key-insights-question-actions button p,
    .st-key-insights-report-actions button p,
    .st-key-analytics-dashboard-toolbar button p,
    .st-key-analytics-kpi-actions button p,
    .st-key-analytics-visualization-actions button p { font-size: .78rem; line-height: 1.2; }
    .st-key-findings-table-header { display: none; }
    .st-key-findings-table [class*="st-key-finding-row-"] [data-testid="stHorizontalBlock"] {
        display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: .55rem;
    }
    .st-key-findings-table [class*="st-key-finding-row-"] [data-testid="stColumn"] { width: auto; }
    .st-key-findings-table [class*="st-key-finding-row-"] [data-testid="stColumn"]:nth-child(2)::before {
        content: "Source Row ID"; font-size: .85rem;
    }
    .st-key-findings-table [class*="st-key-finding-row-"] [data-testid="stColumn"]:nth-child(3) {
        grid-column: 1 / -1;
    }
    .metricverity-brand { gap: .45rem; }
    .metricverity-brand img { width: 1.8rem; height: 1.8rem; }
    .metricverity-brand p { font-size: .8rem; }
    .st-key-v3_header { padding-inline: 2rem; }
    .st-key-source-options [data-testid="stHorizontalBlock"] { flex-wrap: wrap; gap: .55rem; }
    .st-key-source-options [data-testid="stColumn"] { flex: 1 1 100%; min-width: 0; }
    .st-key-profile-mapping-fields [data-testid="stHorizontalBlock"],
    .st-key-profile-mapping-actions [data-testid="stHorizontalBlock"] { flex-wrap: wrap; gap: .55rem; }
    .st-key-profile-mapping-fields [data-testid="stColumn"],
    .st-key-profile-mapping-actions [data-testid="stColumn"] { flex: 1 1 100%; min-width: 0; }
    .st-key-profile-metrics [data-testid="stHorizontalBlock"],
    .st-key-dataset-metrics [data-testid="stHorizontalBlock"] { flex-wrap: wrap; gap: .5rem; }
    .st-key-profile-metrics [data-testid="stColumn"],
    .st-key-dataset-metrics [data-testid="stColumn"] { flex: 1 1 calc(50% - .5rem); min-width: 0; }
    [class*="st-key-dataset-view_"] [data-testid="stColumn"] { min-width: 5rem; }
}
</style>
"""


DARK_RULES = """
MODE {
    --mv-dark-text: #eef6fc;
    --mv-dark-muted: #b9cedd;
    --mv-dark-surface: #192e41;
    --mv-dark-control: #21384b;
    --mv-dark-hover: #315369;
    --mv-dark-selected: #204956;
    --mv-dark-border: #7892a6;
    --mv-dark-focus: #9ff4e8;
}
MODE .stApp {
    color-scheme: dark;
    --mv-background: #112234;
    --mv-card: var(--mv-dark-surface);
    --mv-border: #465e72;
    --mv-primary: #60ccc5;
    --mv-source-selected: var(--mv-dark-selected);
    --mv-component-text: var(--mv-dark-text);
    --mv-component-surface: var(--mv-dark-control);
    --mv-component-background: var(--mv-dark-surface);
    --mv-component-border: var(--mv-dark-border);
    --mv-component-focus: var(--mv-dark-focus);
    color: var(--mv-dark-text);
}
MODE :is([data-testid="stMain"], [data-testid="stDialog"], [data-testid="stPopoverBody"],
         [data-testid="stPopoverContent"], [role="tooltip"]) {
    color: var(--mv-dark-text);
}
MODE :is([data-testid="stMain"], [data-testid="stDialog"], [data-testid="stPopoverBody"],
         [data-testid="stPopoverContent"]) :is([data-testid="stMarkdownContainer"],
         [data-testid="stText"], [data-testid="stMetricValue"], [data-testid="stMetricLabel"],
         [data-testid="stWidgetLabel"], h1,h2,h3,h4,summary) {
    color: var(--mv-content-text, var(--mv-dark-text));
}
MODE :is([data-testid="stMarkdownContainer"], [data-testid="stText"], [data-testid="stWidgetLabel"],
         [data-testid="stCaptionContainer"], [data-testid="stAlertContainer"]) :is(p,span,li,strong,em,small) {
    color: inherit;
}
MODE [data-testid="stCaptionContainer"] { color: var(--mv-content-text, var(--mv-dark-muted)); }
MODE [data-testid="stAlertContainer"] {
    --mv-content-text: #d6edff;
    --mv-alert-surface: #203b55;
    --mv-alert-border: #75a5cb;
    background: var(--mv-alert-surface);
    color: var(--mv-content-text);
    border: 1px solid var(--mv-alert-border);
}
MODE [data-testid="stAlertContainer"]:has([data-testid="stAlertContentSuccess"]) {
    --mv-content-text: #d0f8e6;
    --mv-alert-surface: #173e36;
    --mv-alert-border: #78bca6;
}
MODE [data-testid="stAlertContainer"]:has([data-testid="stAlertContentWarning"]) {
    --mv-content-text: #fff0c2;
    --mv-alert-surface: #483719;
    --mv-alert-border: #d6ad61;
}
MODE [data-testid="stAlertContainer"]:has([data-testid="stAlertContentError"]) {
    --mv-content-text: #ffdfdf;
    --mv-alert-surface: #512b33;
    --mv-alert-border: #d996a2;
}
MODE [data-testid="stAlertContainer"] :is([data-testid^="stAlertContent"], [data-testid="stMarkdownContainer"], a) {
    color: var(--mv-content-text);
}
MODE [data-testid="stAlertContainer"] svg { color: var(--mv-content-text); }
MODE [data-testid="stAlertContainer"] a { text-decoration: underline; }
MODE :is([data-testid="stVerticalBlockBorderWrapper"], [data-testid="stExpander"], [data-testid="stMetric"],
         [data-testid="stDialog"] [role="dialog"], [data-testid="stFileUploaderDropzone"],
         [data-testid="stPopoverBody"], [data-testid="stPopoverContent"], [role="tooltip"]) {
    background: var(--mv-dark-surface);
    color: var(--mv-dark-text);
    border-color: var(--mv-dark-border);
}
MODE [data-testid="stExpander"] :is(details, summary, [data-testid="stExpanderDetails"]) {
    color: var(--mv-dark-text);
    background: var(--mv-dark-surface);
    border-color: var(--mv-dark-border);
}
MODE [data-testid="stExpander"] summary:hover { background: var(--mv-dark-hover); }
MODE [data-testid="stExpander"] summary:focus-visible {
    outline: 2px solid var(--mv-dark-focus);
    outline-offset: -2px;
}
MODE :is([data-testid="stMain"], [data-testid="stDialog"], [data-testid="stPopoverBody"],
         [data-testid="stPopoverContent"]) :is(button[kind^="secondary"], button[kind="tertiary"],
         button[data-testid^="stBaseButton-secondary"], button[role="tab"], button[role="radio"]) {
    color: var(--mv-dark-text);
    background: var(--mv-dark-control);
    border-color: var(--mv-dark-border);
}
MODE :is([data-testid="stPopoverBody"], [data-testid="stPopoverContent"])
     button:not([kind^="primary"]) {
    color: var(--mv-dark-text);
    background: var(--mv-dark-control);
    border-color: var(--mv-dark-border);
}
MODE :is([data-testid="stMain"], [data-testid="stDialog"], [data-testid="stPopoverBody"],
         [data-testid="stPopoverContent"]) button:not([kind^="primary"]):enabled:hover {
    background: var(--mv-dark-hover);
}
MODE :is([data-testid="stMain"], [data-testid="stDialog"], [data-testid="stPopoverBody"],
         [data-testid="stPopoverContent"]) button:not([kind^="primary"]):is(:active,[aria-selected="true"],[aria-checked="true"]) {
    background: var(--mv-dark-selected);
    border-color: var(--mv-dark-focus);
}
MODE :is([data-testid="stMain"], [data-testid="stDialog"], [data-testid="stPopoverBody"],
         [data-testid="stPopoverContent"]) button:disabled {
    color: var(--mv-dark-muted); background: var(--mv-dark-control); border-color: var(--mv-dark-border); opacity: 1;
}
MODE button :is(p,span,svg) { color: inherit; }
MODE button:focus-visible { outline: 2px solid var(--mv-dark-focus); }
MODE [data-testid="stMain"] a:not([data-testid="stAlertContainer"] a) { color: #8de1e5; }
MODE [data-testid="stTable"] :is(th,td) {
    color: var(--mv-dark-text); background: var(--mv-dark-surface); border-color: var(--mv-dark-border);
}
MODE :is([data-baseweb="input"], [data-baseweb="base-input"], [data-baseweb="textarea"], [data-baseweb="select"] > div,
     [data-baseweb="popover"], [role="listbox"], [role="option"]) {
    background: var(--mv-dark-control); color: var(--mv-dark-text); border-color: var(--mv-dark-border);
}
MODE :is(input,textarea,[role="combobox"],[data-baseweb="select"] svg) { color: var(--mv-dark-text); }
MODE :is(input,textarea)::placeholder { color: var(--mv-dark-muted); }
/* React Aria controls and floating menus use independent surface styles. */
MODE :is([data-testid="stSelectbox"], [data-testid="stMultiSelect"], [data-testid="stTextInput"],
         [data-testid="stTextArea"], [data-testid="stNumberInput"], [data-testid="stTimeInput"])
     :is(input,textarea,[role="combobox"],[data-rac][role="group"],[data-rac][role="button"],
         [data-rac]:has(> [role="combobox"])) {
    background-color: var(--mv-dark-control); color: var(--mv-dark-text); border-color: var(--mv-dark-border);
}
MODE :is([data-testid="stSelectbox"], [data-testid="stMultiSelect"]) :is([role="combobox"] *,svg) {
    color: var(--mv-dark-text);
}
MODE :is([data-rac][data-trigger="ComboBox"],[data-rac][data-trigger="Select"],[data-rac][role="listbox"],
         [data-testid="stTooltipContent"],[role="tooltip"]) {
    background-color: var(--mv-dark-control); color: var(--mv-dark-text);
}
MODE [role="option"]:is([data-focused],[data-hovered],[data-pressed],[aria-selected="true"]) {
    background-color: var(--mv-dark-hover); color: var(--mv-dark-text);
}
MODE :is(input,textarea,[role="combobox"],[role="option"]):is(:disabled,[aria-disabled="true"],[data-disabled]) {
    background-color: #283d50; color: #b6cad9; opacity: 1;
}
MODE :is([role="combobox"],[role="option"],input,textarea):focus-visible {
    outline: 2px solid #9ff4e8; outline-offset: -2px;
}
MODE :is([data-testid="stCodeBlock"],[data-testid="stCodeBlock"] pre,
         [data-testid="stMarkdownContainer"] :not(pre) > code) { background: #21384b; color: #eef6fc; }
MODE [data-testid="stCodeBlock"] code * { color: #eef6fc !important; }
MODE .mv-model-canvas {
    --mv-model-surface: var(--mv-dark-surface);
    --mv-model-text: var(--mv-dark-text);
    --mv-model-separator: var(--mv-border);
    --mv-model-connector: var(--mv-dark-focus);
}
MODE [data-testid="stPlotlyChart"] .hoverlayer .hovertext path { fill: var(--mv-dark-control) !important; }
MODE [data-testid="stPlotlyChart"] .hoverlayer .hovertext text { fill: var(--mv-dark-text) !important; }
MODE [data-testid="stPlotlyChart"] { background: #192e41; }
MODE [data-testid="stPlotlyChart"] .main-svg { background: transparent !important; }
MODE [data-testid="stPlotlyChart"] :is(.main-svg .bg, .main-svg .legend .bg) { fill: #192e41 !important; }
MODE [data-testid="stPlotlyChart"] :is(.gtitle,.xtick text,.ytick text,.legendtext,.xtitle,.ytitle) {
    fill: #eef6fc !important;
}
"""


def theme_markup(theme):
    marker = {"Light": "light", "Dark": "dark", "System": "system"}[theme]
    dark = DARK_RULES.replace("MODE", "body:has(#mv-theme-dark)")
    system = DARK_RULES.replace("MODE", "body:has(#mv-theme-system)")
    return (f'<span hidden id="mv-theme-{marker}"></span><style>{dark}'
            f'@media (prefers-color-scheme: dark) {{ {system} }}</style>')


def application_header() -> None:
    st.html(STYLES + theme_markup(DISPLAY.get()["theme"]))
    with st.container(key="v3_header", horizontal=True, wrap=False,
                      horizontal_alignment="distribute", vertical_alignment="center"):
        st.html(
            f'<header class="metricverity-brand"><img src="{_LOGO_URL}" alt="">'
            '<div><strong>MetricVerity AI</strong><p>Every Metric. Verified.</p></div></header>'
        )


def application_footer() -> None:
    with st.container(key="v3_footer"):
        st.html('<footer class="metricverity-footer">Designed &amp; Developed by Sana Khannam.</footer>')
