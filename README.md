# Job Hub

A private job search register powered by your Codex or Claude assistant.

Run `python3 -B job-search/app/serve.py --open`, then upload your résumé and set
your search preferences. See [setup, workflow and operations](job-search/README.md).

This is a clean code-only distribution. It starts empty and enables no timer.
Search progress appears in a green panel while jobs are being found and checked.
Personal data stays in your own private workspace. No license has been selected yet.

## Getting started

1. [Download the ZIP](https://github.com/emilton/job-hub/archive/refs/heads/main.zip) and unzip it.
2. Open the extracted `job-hub-main` folder in Codex or Claude Code.
3. Give your assistant this prompt:

> Set up Job Hub in this folder. Read AGENTS.md and job-search/README.md. Check
> Python 3.9+ and that your CLI is installed and signed in; help me complete any
> missing setup. Configure job searches to use you with normal permissions and
> web access. Start the local app and open its setup screen in my browser.

Supports macOS and Linux. The platform itself needs no API key. Your assistant
will use Codex CLI or Claude Code for searches; Claude users need
`JOB_SEARCH_PROVIDER=claude` when starting the app.

In the browser, upload your résumé, enter your job interests, salary target and
commute location, then click **Save and run first search**. Results appear in the
register. Star roles or mark them **Applied** to guide later searches, and click
**Run search** whenever you want another search. New installs have no daily schedule.

## Example

These screenshots use fictional résumé and job data.

**1. Enter your search.** Upload a résumé and describe the work, salary target and commute.

![Data-entry screen with a fictional résumé and search preferences](docs/images/setup-example.jpg)

**2. Review the results.** Compare jobs, star interesting roles and track applications in the register.

![Populated job register with fictional jobs and separate commute, pay, company and resilience assessments](docs/images/results-example.jpg)
