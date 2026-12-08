# Job Hub

A private, local job search register for a person working with Codex or Claude.
The assistant researches and assesses jobs; the browser holds the rolling register,
feedback, evidence, application history and documents. One shared implementation
serves fresh installs and existing searches with preloaded private data.

## Start

Requires Python 3.9+ on macOS or Linux. The server uses only the Python standard
library. Install and sign in to Codex CLI or Claude Code separately with your usual
tools and permissions. No API key is required by this platform itself.

```sh
python3 -B job-search/app/serve.py --open
```

Open the printed loopback address. A new install starts with résumé upload, work
interests, salary target, currency/pay period and commute origin. Optional fields
capture geographic scope, work arrangement, commute/attendance exceptions, team
and manager preferences, work scope, travel, sectors, exclusions, eligibility and
adjacent interests. A city or neighborhood is enough for the origin. Résumés may
be PDF, DOCX, UTF-8 TXT or Markdown, up to 8 MB.

**Save and run first search** saves the private profile and queues the first run.
It adds all worthwhile concrete openings found during the bounded run, without a
recommendation quota. Every later run starts with **Run search**. Reloading or
**Refresh view** only reads saved data. Search preferences remain editable. A green
progress panel stays visible while a search is running, and the button changes to
Searching. The results update automatically when the run finishes.

Use your installed assistant to configure its discovery/web access and permitted
workspace writes before searching. Missing sign-in, permissions or web access must
produce a visible failed run, not a successful empty result. There are no embedded
credentials, approval bypass flags or forced models. A run lasts up to 30 minutes;
it cannot promise exhaustive internet coverage. A feed is limited to 1,000 roles
and 5 MB as an import safety boundary. Additional runs continue discovery.

Codex is the default search runner. To use Claude Code:

```sh
JOB_SEARCH_PROVIDER=claude python3 -B job-search/app/serve.py --open
```

Claude uses print mode, JSON output and a JSON schema; the completion is read from
`structured_output`. See the [Claude CLI documentation](https://code.claude.com/docs/en/headless).
Both runners retain the user's authentication, model and approval settings.
An assistant can also research in chat and import a verified feed using the tools
below. Search prompts and the feed contract are provider independent.

## Register and learning

**Main Positions** follows the saved work profile. **Other Positions** explores
adjacent or unfamiliar work, explaining attraction and consequential transfer gaps.
Both retain separate assessments of people, interesting work, base pay, commute,
attendance, travel, qualifications, eligibility and employment resilience.
Unknown evidence stays unknown; confirmed conflicts stay visible. No overall fit
score combines these judgments.

Stars pin jobs within their register and act as positive work examples. Marking
**Applied** records the action date and supplies another positive example. The
assistant reads actual descriptions, duties, qualifications and work assessments
from both. A job that is starred and applied counts once as an example. Unstarring
or undoing Applied removes that active signal; event history remains. Archiving
alone expresses no dislike or employer exclusion. A star or application does not
endorse every job attribute or establish a candidate qualification.

Each run rebuilds source-linked inferred themes in `notes/learned-preferences.json`
from current feedback. Explicit user settings take precedence. Inferred interests
never silently change salary, geography, exclusions or eligibility requirements.
This is contextual preference learning for the search assistant, not model fine-tuning.

Sort, filter, direct `#job/<id>` links, browser Back, full posting snapshots,
independent evidence dates, registered document downloads, and the Map view share
the same saved jobs. **Work on application** supplies a role-specific prompt for
Codex or Claude. Existing configured Codex project links are preserved. The
assistant should begin with supported matches, material gaps and useful questions,
preserve candidate edits, and use any saved application style. Nothing submits an
application or contacts employers automatically.

New installs do not enable scheduling or automatic archiving. Existing configured
timers and archive preferences survive migration. A historical document-generation
endpoint has been retired; saved documents and generation history remain readable.
Keep private host-specific systemd and desktop integration settings out of releases.

## Storage and agent workflow

`job-search/data/jobs.sqlite3` is the durable register. `profile.json`, uploaded
résumés, posting snapshots, search run logs and derived feedback exports live next
to it under `job-search/data/`. Keep the entire data directory private. Existing
career files and detailed preferences may remain in the project as private context
files listed by the migrated profile. Structured profile edits override older
values on the same topic; other saved details remain useful.

Before discovery, agents must read the current export, profile, résumé and any
listed context files. Do not learn from job titles alone. Cover both registers and
the saved targeted interests. Use employer/ATS evidence, rotate discovery paths,
record distinct-role screening decisions and actual source/access dates, and
distinguish watchlist employers from concrete vacancies. The shared search prompt
in `job-search/prompts/run-search.txt` defines the full workflow and supersedes
older small daily-result quotas in historical private guidance.

```sh
python3 -B job-search/tools/export_context.py --out /tmp/job-search-context.json
python3 -B job-search/tools/import_feed.py --file path/to/feed.json
python3 -B -m unittest discover -s job-search/tests -q
```

The export includes all statuses, active star and application descriptions, event
history, profile context, freshness and active search state. Treat it as private.
Agents must not edit the database or derived `applied-register.json` and
`search-feedback.json` directly. Browser actions own dispositions and stars.
Research imports deduplicate employer/requisition and canonical posting/application
URLs across both registers and all statuses. They preserve IDs, placement, stars,
Applied/history dates, documents and the first recommendation date. Imports
validate the entire feed before committing. Missing jobs remain in the register.
An empty successful feed advances freshness without removing anything. Failed
research must not advance freshness. Incoming research never sets or clears stars.

Feed example (fictional; do not import as real research):

```json
{
  "checkedOn": "2026-12-08",
  "summary": "One concrete lead; pay and team evidence remain unknown.",
  "jobs": [{
    "id": "example-123",
    "employer": "Example Employer",
    "title": "Project Lead",
    "requisition": "123",
    "location": "City, State",
    "sourceUrl": "https://example.com/jobs/123",
    "applicationUrl": "https://example.com/jobs/123/apply",
    "checkedOn": "2026-12-08",
    "recommendedOn": "2026-12-08",
    "postingStatus": "Employer listing; label actual verification status",
    "register": "main",
    "status": "recommended",
    "highlight": "The responsibility that makes this interesting",
    "uncertainty": "The consequential uncertainty",
    "nextQuestion": "The next useful screening question",
    "summary": {"basePay": "Unconfirmed", "description": "Actual duties from the posting", "qualifications": ["Employer-listed requirement"]},
    "size": {"label": "Unknown", "detail": "Headcount not verified", "sourceUrl": ""},
    "rating": {"display": "Unavailable", "detail": "Companywide opinion not verified", "url": "", "checkedOn": ""},
    "company": {"description": "Factual company description", "sector": "Specific sector", "website": "https://example.com", "checkedOn": "2026-12-08"},
    "assessments": {"work": "Responsibilities and fit evidence", "people": "Unknown", "pay": "Unknown base; do not substitute the user's target", "commute": "Unmeasured; actual site unknown", "attendance": "Unknown", "eligibility": "Unknown", "qualifications": "Supported matches and material transfer gaps"},
    "resilience": {"modelVersion": "1.0", "assessedOn": "", "headline": "Not assessed", "factors": {}},
    "evidence": [{"label": "Employer posting", "url": "https://example.com/jobs/123", "checkedOn": "2026-12-08", "note": "What the source establishes"}]
  }]
}
```

Every new Other role uses `register: "other"` and an `explorationReason`.
Full employer text belongs in `data/postings/<saved-job-id>.json` with `url`,
`capturedOn`, `text` and optional `method`/`note`. It is served only if its URL
matches the saved role. Summaries are not full posting snapshots. Dated evidence
and reports go in private `sources/` and `reports/` folders.

The separate resilience model uses demand durability 30%, funding strength 30%,
role durability 20%, and AI task resilience 20%. Supported raw integer grades
range from 0 (severe evidenced exposure) through 1 (exposed), 2 (mixed), 3
(comparatively durable), to 4 (unusually strong supported case). The factor keys are `demand`, `funding`, `role` and `ai`. Each needs
`grade`, `rationale`, `evidence: [{label, url, asOf, checkedOn}]`. Unknown grades are
null. Known contributions form the lower bound; unknown weights give the remaining
possible contribution. Never normalize partial evidence into a complete score.
The UI rescales the AI factor to 0–5. Sector labels earn no points. This working
index is neither an overall fit score nor an employment guarantee.

## Map and private hosting

The map sends no job or origin data to a mapping service. Bundled city lookup
covers US places; detailed road layers currently cover Chicagoland and a surrounding
regional network, alongside the broader basemap. Places outside this coverage are
listed as unmapped, with no invented coordinates. New installs fit saved positions. A migrated instance may retain a private
`profile.json` mapView with `label` and `bounds: [[west, south], [east, north]]`.
Changing the commute origin clears that preset. Extend the public data layers with
the `build_map_*.py` tools if needed. Public data sources are the
[Census Gazetteer](https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.html),
[Census TIGER/Line](https://www.census.gov/geographies/mapping-files/time-series/geo/tiger-line-file.html)
and [Natural Earth](https://www.naturalearthdata.com/about/terms-of-use/).

A verified origin point may be saved privately as `data/home-map-location.json`
using `lat`, `lng`, `precision` (`address-point` or `street-range`) and the current
`api.map_origin_fingerprint()` as `addressFingerprint`. Only the map requests this
point; changing the origin invalidates it. No external geocoding happens on upload. A private `commuteOriginLabel` may show
only a city or neighborhood in the preferences form while retaining the precise
`commuteOrigin` for commute research. Saving an unchanged label preserves the
private origin; entering a different origin replaces it and clears the label.

The server binds only to loopback. `--port` changes the local port. Remote private
hosting requires an authenticated reverse proxy with a configured HTTPS
`JOB_SEARCH_ORIGIN`, a `JOB_SEARCH_OWNER` checked against the proxy's
`Tailscale-User-Login` header, and optional space-separated `JOB_SEARCH_ALIAS_ORIGINS`.
The proxy must overwrite identity headers and prevent direct remote backend access.
Writes check the exact allowed origin and JSON content type; downloads use opaque
saved IDs and bounded paths. Do not expose the unauthenticated loopback backend
directly to a public network.

## Backup and prepare a distribution

Use SQLite's backup API while running, and keep that database snapshot together
with `job-search/data/` and any private career/context files. Stop writes while
copying the other private files for a coordinated move. Document paths are absolute
in the register; an agent must rebase and verify them if moving the private search.
Code-only distributions intentionally include none of this data.

```sh
python3 -B job-search/tools/export_release.py --out /tmp/job-hub.zip
```

The exporter uses a fixed source allowlist, rejects symlinks, scans for common
private identifiers/secrets and creates a per-file SHA-256 manifest. It never copies
SQLite, résumés, feeds, application documents, logs, private settings, old starter
code, personal project instructions, timers or Git history. Review the clean ZIP
before selecting a license and publishing a new repository. This command does
not create a GitHub repository, commit or push anything.
