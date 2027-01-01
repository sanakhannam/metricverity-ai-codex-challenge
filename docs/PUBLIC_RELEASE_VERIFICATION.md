# Public release verification

Owner-executed verification, 2 January 2027 (IST).

Tested source archive revision: `47f776824c7e7efa48de259e5b1bdf758ff25341`.

- Fresh isolated virtual environment on macOS, Python 3.14.6.
- `python -m pip install -r requirements.txt`: successful.
- `python -m pip check`: No broken requirements found.
- `python -m pytest -q -p no:cacheprovider tests`: **185 passed in 24.48s**, across the seven included public test modules.
- `python -m streamlit run app.py --server.address=127.0.0.1 --server.port=8510`: server started at 01:17:11 IST; owner confirmed browser rendering.
- Public live URL: https://metricverity-ai.streamlit.app/ — owner screenshot at 01:21 IST in Chrome Incognito showed the application, nine navigation entries and loaded synthetic sales sample (12 records, 6 columns, 3 missing cells, 1 duplicate record), without a visible login prompt or error.

## Scope and limitations

This is a fresh run of the included public suite, not an exhaustive private regression or a new functional test of every workspace. The live deployment's exact source revision was not verified. The screenshot showed nine navigation entries and a footer reading Workspace 1 of 8; the counting convention was not investigated. No runtime code was changed for this documentation update.
