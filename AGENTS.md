# AGENTS.md

Guidance for AI coding agents working in this repository.

## Project overview

A single [Agent Skill](https://agentskills.io/specification) that teaches an agent to use the
[Google Search Console API](https://developers.google.com/webmaster-tools/about) (Search Analytics,
URL Inspection, Sitemaps, Sites) correctly and within quota.

## Structure

```
google-search-console-api-skill/
├── README.md
├── LICENSE
├── .claude-plugin/            # Claude Code plugin + marketplace manifests
├── .antigravity-plugin/       # Antigravity plugin manifest
├── .cursor-plugin/            # Cursor plugin manifest
├── codex/, .agents/plugins/   # Codex plugin + marketplace (codex/skills → ../skills)
├── gemini-extension.json      # Gemini CLI extension manifest
├── .github/workflows/ci.yml   # compile, pyflakes, tests on Python 3.9 and 3.14
├── tests/                     # stdlib unittest: gsc.py against a mock API + repo consistency
└── skills/
    └── google-search-console-api/
        ├── SKILL.md           # main instructions (keep under 500 lines)
        ├── scripts/
        │   └── gsc.py         # stdlib-only CLI (Python 3.9+)
        └── references/
            ├── LIMITS.md
            ├── SEARCH-ANALYTICS.md
            ├── URL-INSPECTION.md
            ├── SITES-AND-SITEMAPS.md
            ├── AUTH-AND-SETUP.md
            ├── ERRORS.md
            └── BATCH-AND-PERFORMANCE.md
```

## Conventions

- **SKILL.md** stays under 500 lines. Look-up material goes in `references/`.
- **Descriptions** carry trigger phrases so the skill activates on the right prompts.
- **Every number** (quotas, row limits, dates) must trace to a Google doc listed in SKILL.md's
  Sources. Keep the quota tables in LIMITS.md and SKILL.md in sync.
- **gsc.py**: standard library only (optional `google-auth`), Python 3.9-compatible syntax (no
  `match`, no `X | Y` at runtime), data to stdout, logs to stderr, writes require `--yes`, never
  print tokens.
- Bump the version in all manifests (`.claude-plugin/plugin.json`, `.antigravity-plugin/`,
  `.cursor-plugin/`, `codex/.codex-plugin/`, `gemini-extension.json`), SKILL.md `metadata.version`
  and `gsc.py __version__` together.

## Accuracy notes

- Google updates the limits page and adds Search Analytics fields (e.g. `brandedClassification`,
  `webMultimodal`, `filterLists`) without a version bump. Re-check
  https://developers.google.com/webmaster-tools/limits and the
  [`searchconsole` v1 discovery doc](https://searchconsole.googleapis.com/$discovery/rest?version=v1)
  when editing.
- Revision 20261209 (2026-12-09) added `scope` (`overall` / `generativeAi`) to
  `searchanalytics.query` and platform properties (`sc-creator-profile:` site URLs with
  `platformProperty`) to Sites. Both are covered as of 0.2.0.
- `urlTestingTools.mobileFriendlyTest` is still in the discovery doc but the Mobile-Friendly Test
  was retired in December 2023. Don't add it back.

## Testing changes

1. `python3 -m unittest discover -s tests -v` (standard library only; no credentials or network).
   It covers dry-runs of every subcommand, paging past 25k rows, rate-limit retry,
   `quotaExceeded` and daily-quota stops (exit 3), gzip, the inspect ledger, token refresh,
   read-timeout retry, CSV output, and repo consistency (versions in sync, SKILL.md under 500
   lines, frontmatter, reference links). Add a test with every gsc.py behaviour change.
2. `pyflakes skills/google-search-console-api/scripts/gsc.py tests/`.
3. Run the tests on Python 3.9 too (`uv run --no-project --python 3.9 --with pyyaml python -m
   unittest discover -s tests`). CI does both on every push and pull request.
4. For manual checks against a mock server, `GSC_API_ROOT=http://127.0.0.1:PORT` and
   `GSC_ACCESS_TOKEN=...` point gsc.py at it.
5. With real credentials: `gsc.py sites`, `gsc.py freshness <site>`, a one-day `query`.
