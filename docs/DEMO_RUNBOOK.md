# Demo runbook: "An AI engineer fixes a production bug, and we can see everything it does"

A 10-minute live demo for a technical audience. Everything runs on your laptop; the only things that need the
internet are GitHub and the LLM APIs.

**The story in one line:** Grafana shows the store failing -> a bug report is filed -> an AI agent reproduces
the bug with a test, fixes it and opens a pull request -> CI is green -> *a human* merges -> the error rate
drops. Then a second dashboard shows what the AI itself did: which model answered, tokens, failures, fallbacks.

---

## Cheat sheet (copy and paste)

```powershell
cd "D:\Grocery store"

# before the audience arrives
.venv\Scripts\python -m agent demo-reset --yes        # bugs back, issues reopened, store rebuilt
.venv\Scripts\python -m agent check --ping             # keys, GitHub, collector, one real LLM call
docker compose ps                                      # all running; loadgen included

# during the demo
.venv\Scripts\python -m agent watch --interval 10      # waits for the agent-fix label on an issue
git pull                                               # after the PR is merged
docker compose up -d --build store                     # deploy the fix (about 10 seconds)

# backup
.venv\Scripts\python -m agent run --issue 2            # opens a ready-made PR (SAVE10 bug)
```

| Open in the browser | URL |
|---|---|
| Store (the shop) | http://localhost:8000 |
| Grafana: *FreshCart - Store overview* | http://localhost:3000 |
| Grafana: *FreshCart - AI agent* | http://localhost:3000/d/freshcart-agent |
| Issue #1 on GitHub | https://github.com/githubaravind/freshcart-agentops/issues/1 |

---

## 30 minutes before: pre-flight

- [ ] Docker Desktop running, internet working (GitHub and the LLM APIs are the only outside dependencies).
- [ ] `python -m agent demo-reset --yes` finished. It restores the planted bugs in `store/`, reopens issues 1-5,
      closes old agent PRs and rebuilds the store. Warning: it **pushes a commit to `main`**.
- [ ] `python -m agent check --ping` shows every line `[ok]` including `telemetry: collector reachable`.
- [ ] Wait about 3 minutes. On the store dashboard the **5xx error rate** box must be **red** (5% or more).
      If it is not, raise the share of mango orders: set `MANGO_PROBABILITY=0.4` in `.env` and run
      `docker compose --profile load up -d`.
- [ ] **Backup PR:** run `python -m agent run --issue 2` once. It leaves a real pull request open (SAVE10 fix)
      that you can show if the live run stalls. It does not touch issue #1, so there is nothing to conflict.
- [ ] Take two screenshots for the slide: the red box, and later the green box (they are your plan C).
- [ ] Browser tabs, in this order: (1) Store overview dashboard, (2) AI agent dashboard,
      (3) issue #1, (4) the store shop at :8000. Terminal font large (Ctrl + mouse wheel).
- [ ] On the AI dashboard set the time range to **Last 15 minutes** so the numbers start from the live run
      and do not include your rehearsal. Refresh stays at 10 s.
- [ ] Close notifications, plug in the charger, mute chat apps.

---

## The 10 minutes

| Time | Scene | What you do | What you say |
|---|---|---|---|
| 0:00 | **1. The setup** | Slide or the README diagram. | "A small online grocery store with real observability, and an AI engineer that takes bug reports and sends pull requests. Everything you see runs on this laptop." |
| 1:00 | **2. Something is wrong** | Tab 1. Point at the red **5xx error rate** box. Scroll to **Failed traces**, click a trace ID. Click the red span: it shows the `ZeroDivisionError` in the stock check. Then **Store error logs**. | "This is the on-call experience: metrics say something is broken, a trace says where, logs say why. Every order that contains mangoes fails, and that is why roughly one request in ten is an error." |
| 2:30 | **3. Report it** | Tab 3: show issue #1. Read the title and note it only describes the symptom. Add the label **`agent-fix`**. Switch to the terminal running `agent watch`. | "A customer wrote this, with no hint at the cause. Adding this label is the human handing the issue to the AI." |
| 3:00 | **4. Watch it work** | Terminal: narrate the lines as they appear (list files, search, read, write test, run tests, fix, run tests, finish). Then Tab 2 (AI dashboard): the tiles start counting. | "First it explores the code. Then it writes a test that fails because of the bug. Only then does it change the code, and it must make the whole suite pass." |
| ~4:30 | **5. The pull request** | The terminal prints the PR link. Open it. Show: root cause, **Files changed** (one fix, one new test), the **Verification** section, **How the AI did it**, and the green CI tick. Click **Merge pull request**. | "It never merges its own work. A person reviews, CI has to be green, and the runner re-ran the tests on a clean copy rather than trusting the model's word." |
| 6:30 | **6. Deploy and prove it** | Terminal: `git pull`, then `docker compose up -d --build store`. Go to Tab 1 and keep it open while you continue. | "Now we deploy. The dashboard looks at the last two minutes, so give it a moment to catch up." |
| 7:00 | **7. Watching the AI itself** | Tab 2. Walk down the dashboard (see the next section). Open the run in **Agent runs** to show the trace waterfall. | "A second question for any AI feature: what is it doing, what does it cost, and how reliable is it?" |
| 9:15 | **8. The payoff** | Back to Tab 1: the red box falls to **0.0%** and turns green. | "Bug reported, reproduced, fixed, reviewed, deployed. The error rate is back to zero, and every step of the AI's work is on record." |
| 9:45 | **9. Close** | Three takeaways. | "Observability tells you what to fix. An agent can do the first draft. A human stays in charge. And you need observability on the AI as well." |

### Walking the AI dashboard (scene 7, about 2 minutes)

1. **Top row:** runs, PRs opened, failed calls (orange if any), tokens used, time lost to rate limits.
2. **Which model did the work:** the router tries free models first. Point at the split between providers and the speed bars. "Free tiers are slower and have limits; here is the price of free."
3. **When the free tiers push back:** "These are real failures: 429 means we hit the free limit. The conversation moved to another model in the middle of the task and carried on."
4. **What the agent did:** test runs show one red **fail** and then **pass**. "That is the bug being reproduced, then fixed."
5. **Agent runs table:** click the trace ID. "One run, step by step. Red spans are model calls that failed."

---

## If something goes wrong

| Situation | What to do |
|---|---|
| The agent has not started 20 s after you add the label | Check the terminal is running `agent watch`. Or run `python -m agent run --issue 1` in a second terminal. |
| The terminal says "all providers are rate-limited; waiting" | Say it out loud: "that is a free tier doing its job". The dashboard shows the wait. The agent waits up to 4 minutes per call. Fill the time with scene 7. |
| The agent takes longer than about 3 minutes | Open the **backup PR** (issue 2, SAVE10) and continue the story from "the pull request". Say the live run is still going. |
| No model is available at all | The issue is left untouched. Use the backup PR and the screenshots from pre-flight. |
| Red box does not turn green | The dashboard window is 2 minutes. Confirm with `docker compose ps` that the store was rebuilt, then wait. If still red, show your green screenshot and move on. |
| A dashboard panel is empty | Set the time range to the last 15 minutes and refresh. The trace tables only see runs from about the last 30 minutes. |
| Grafana will not load | `docker compose restart grafana`, wait 20 s. |
| GitHub is slow | Keep talking about the guardrails while the page loads. |

---

## After the demo: reset for the next audience

```powershell
.venv\Scripts\python -m agent demo-reset --yes
```

This does four things, and shows what it did:

1. `store/` on `main` goes back to the first commit (all five bugs) as a new commit, pushed to GitHub.
2. Issues 1-5 are reopened with only the `bug` label. The agent's comments are removed.
3. The agent's pull requests are closed and its `agent/*` branches are deleted.
4. The store is rebuilt and the load generator started.

It stops with a message if you have uncommitted changes or are not on `main`. Add `--wipe-workspace` to delete old
agent clones, `--no-docker` to skip the rebuild, `--issues 1-3` to reset fewer issues.

---

## Talking points and likely questions

**Why is it safe?**
The agent has no shell, no network and no delete tool. It can read the `store/` folder, write only to
`store/app` and `store/tests`, and run the tests. Issue text is treated as untrusted. After the model says it is
done, the runner re-runs the entire suite, checks that nothing outside `store/` changed, warns if no test was
added, and only then opens a pull request. A human reviews and merges.

**What if the AI is wrong?**
Then the tests, CI or the reviewer should catch it. Review is the point: for the mango fix, the question to ask is
"is a mango that has stock still shown as in stock, or did we just hide the crash?" That is exactly the kind of
check a person should make before merging. If a bad fix does slip through, `git revert` undoes it and the
dashboards show the effect within minutes.

**What does it cost?**
Nothing for the demo: free Gemini and Groq tiers first, Claude as the fallback. The price of free is slower
answers and rate limits, and the dashboard measures both.

**Why OpenTelemetry?**
One open standard for the store and for the AI. The agent uses the same collector, the same Grafana and the same
traces as the store, and its attribute names follow the OpenTelemetry GenAI conventions. No prompts, code or
issue text are recorded, only counts, timings and names.

**Which model is best?**
Ask the dashboard. Speed, tokens, failures and fallbacks are measured per provider, so the choice is evidence rather
than opinion.

**Could it merge its own pull requests?**
Technically yes, and that is a deliberate choice not to. The value of the demo is a person in control, with the
AI doing the first draft and the evidence.

**What if the issue contains a malicious instruction?**
It is treated as data. The agent's system prompt says so, and its tools cannot reach anything outside `store/`.

---

## Closing slide (three lines)

1. Observability finds the problem: metrics -> traces -> logs.
2. An agent does the first draft of the fix: reproduce, fix, verify, open a PR.
3. A human decides, and observability on the AI itself shows what it did and what it cost.
