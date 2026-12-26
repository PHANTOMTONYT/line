# Line: a peer-to-peer agent harness

**Live demo: https://44-243-106-87.sslip.io** (the home page is public and shows the pairing QR; the app itself needs an access token, see section 2).
Start with the files at the root of this zip (table below). Deeper module map: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). **Section 7 has the extra context** (key terms, every touch point, the tools, API checks you can run without a browser, expected results, design decisions).

## If you are a coding agent asked to install Line

Goal: Line running on this Windows PC, with the **Line** icon on the Desktop. Do these in order and stop at the first failure. Do not print, log or commit any key.

1. Check: `python --version` is 3.11 or newer (if not, tell the user to install it from python.org and re-run); `git --version` works. Node.js 20+ is optional (only for the full web app).
2. Get the code: `git clone https://github.com/PHANTOMTONYT/line` then `cd line` (the repo may be private: use `gh repo clone PHANTOMTONYT/line` if the user is signed in to GitHub).
3. Run `powershell -ExecutionPolicy Bypass -File install.ps1` (about 3 minutes). It creates `backend/.venv` and `desktop/.venv`, installs the requirements, copies `.env.example` to `.env`, builds `web/dist` if Node exists, makes the Desktop shortcut and starts Line.
4. Verify: `curl http://localhost:8080/health` returns `{"ok":true,...}`; then `curl -X POST http://localhost:8080/api/v1/tasks -H "content-type: application/json" -d "{\"instruction\":\"open the calculator and search 30 plus 44\",\"source\":\"text\"}"` answers with 74 and the Calculator shows 74.
5. Keys: do NOT ask the user to paste keys to you. Send them to **You > API keys** inside Line (`http://localhost:8080/app2/#you`, the installer opens it): they pick the type from the drop-down, paste the key and press Save & test; Line checks it and applies it with no restart. (Only if the user insists on files: `OPENAI_API_KEY`, `SARVAM_API_KEY`, `TAVILY_API_KEY` in `.env`, then restart.) Keys are optional; PC commands work without any.
6. Tell the user: the bar is at the top right; say or type "Hey Line, open YouTube, GitHub and Maps". Common fixes: port 8080 busy (set `PORT` in `.env`), phone offline (same Wi-Fi, no VPN, app open), code changes need a backend restart.

### What is in this submission (all at the root of the zip)
| File | What it is |
|---|---|
| `AGENTS.md` | this guide: setup, environment variables, ports, journeys, what is mocked, architecture and deeper context (section 7) |
| `line_demo.mp4` | demo video (about 3 minutes): the architecture compared with VM-based agents, then the product end to end |
| `Line-slides.pdf` and `Line-slides.pptx` | the shortlist presentation (6 slides): the problem, who has it, what we built, how it works, what is next, and a closing slide |
| `Line-process-deck.pdf` and `Line-process-deck.pptx` | a step-by-step deck of real screenshots of the product: the architecture diagram, joining with one QR, first-visit questions, Telugu and Hindi numbers, live steps, asking instead of guessing, reminders, memory, engines, the PC bar |
| `docs/Line-old-pitch.pptx` | the earlier 7-slide pitch deck (blue and white), ending with the Equal x Line slide |
| `docs/ARCHITECTURE.md` | module-by-module map of the code |
| `README.md` | short overview for GitHub |
| `.env.example` | every environment variable, with no secrets |

**Line runs one private agent whose peers are your own devices.** Your phone, your PC and any laptop you add are equal peers of the same agent:
each can ask it things, and the agent can act on each of them, because they are the devices you are already signed in on. Inside the harness a
supervisor plans a team of role agents (agent to agent) that work in parallel. Scan one QR and a new device joins the same agent and the same memory.
It speaks Telugu, Hindi and English (mixed in one sentence), remembers the user, and **asks before anything that sends a message or moves money.**

"Peer to peer" here means every device is an equal endpoint of one agent. Traffic goes through the harness server you host (your PC or a cloud VM),
not a decentralised mesh. A network of different people's agents talking to each other is the roadmap, not built.

## Why it is different (VM-based agents such as Instinct and Muse, as we read them)

Most computer-using agents work inside a cloud machine (a VM) they rent, and log in to your accounts there. Line goes the other way.

| | VM-based agents | Line |
|---|---|---|
| Where it works | a cloud VM it rents | the devices you already own (phone, PC) |
| Logins | a fresh login and logout inside the VM for every site | none: you are already signed in |
| Your data | in someone else's machine | on your devices and your own server |
| Adding a device | a new VM session | scan one QR: it joins the same agent and memory |
| Models | whatever the vendor runs | an API **or models you host yourself**, per part (below) |
| Risky actions | varies | sends and payments wait for your explicit Yes, enforced in code |
| Language | typed English first | Telugu, Hindi and English mixed; spoken numbers become exact digits |

Think of it as a personal assistant that is **a member of your family, not a stranger renting a room**: it lives on your devices and your server, knows you, already has the keys, and asks before it acts. (This comparison is our reading of that product pattern, not a benchmark.)

## Host your own models

Every part can run on an API or on a server you host. What is built and what is planned:

| Part | API (works today) | Self-hosted |
|---|---|---|
| Language model | OpenAI (or Bedrock) | **Works through any OpenAI-compatible server** (vLLM, llama.cpp, LM Studio, a Qwen model). See below. Not run here: the project's cloud account has no GPU. |
| Speech to text, text to speech | Sarvam, or OpenAI | **Planned, not built** (Whisper, Kokoro or an Indic voice on a GPU server). The Engines card lists it as "planned". |
| Memory | local SQLite | **Always self-hosted** by design (your server; Postgres is available for many accounts). |
| Browser use | your PC's Chromium, or AWS AgentCore | **Always runs on your own machine** by design. |
| Phone and PC control | Android accessibility service; PC browser | on your own devices only; always your choice to switch on |

**Point the agent at your own model server** (example: Qwen on vLLM; the model must support tool calling):
```bash
vllm serve Qwen/Qwen2.5-7B-Instruct --port 8000 --enable-auto-tool-choice --tool-call-parser hermes
```
then in `.env`:
```
LLM_PROVIDERS=compat
COMPAT_BASE_URL=http://localhost:8000/v1
COMPAT_API_KEY=local
COMPAT_SMART_MODEL=Qwen/Qwen2.5-7B-Instruct
COMPAT_FAST_MODEL=Qwen/Qwen2.5-7B-Instruct
```
Restart the backend; the **You > Engines** card shows the model as connected. The whole stack (backend, LiveKit, memory service, HTTPS) also runs on your own server with `deploy/publish.py`.

## 1. Quick start (a reviewer's path, about 10 minutes)

### Prerequisites
| Tool | Version | Needed for |
|---|---|---|
| Python | **3.11** (tested 3.11.4) | the backend |
| Node.js + npm | **20 or newer** (tested 24) | building the web app |
| Git | any | cloning |
| Docker | optional | the cloud stack in `deploy/` only |
| Android Studio + JDK 17 | optional | building the Android app (a debug APK is also served by the backend once built) |
| Windows 11 | optional | the always-on-top PC bar "Line bar" (everything else runs on Linux, macOS and Windows) |

No database to install: SQLite is created automatically in `backend/data/` (override with `DATA_DIR`).

### Install and start (Linux / macOS)
```bash
cd backend
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp ../.env.example ../.env            # then edit ../.env (see section 3); the app starts even with every key blank
python -m app.main                    # backend on http://127.0.0.1:8080
# in a second terminal:
cd web && npm install && npm run build   # the backend serves web/dist at /app2/ (restart not needed)
```
### Install and start (Windows)
```bat
cd backend
python -m venv .venv && .venv\Scripts\pip install -r requirements.txt
copy ..\.env.example ..\.env
.venv\Scripts\python -m app.main
cd ..\web && npm install && npm run build
```
Optional demo data: `SEED_DEMO=1 python -m app.seed` (adds invented people and bills; it refuses to touch a real database otherwise).
Optional browser agent: `playwright install chromium` (only the visible-browser tool needs it).

### How to run it: the clear breakdown
Do these in order. Each step says what you should see.

| Step | Do this | You should see |
|---|---|---|
| 1. Get the code | `git clone <repo>` and `cd` into it | folders `backend/`, `web/`, `android/`, `desktop/`, `deploy/` |
| 2. Python environment | `cd backend`, create a venv with Python 3.11, `pip install -r requirements.txt` | no errors (about 800 MB) |
| 3. Settings | copy `.env.example` to `.env`. Put `OPENAI_API_KEY` in it (and `OPENAI_SMART_MODEL` / `OPENAI_FAST_MODEL`). Every other key is optional | with no key the app still starts, in mock mode |
| 4. Start the backend | `python -m app.main` (Windows: `.venv\Scripts\python -m app.main`) | the log says it is listening on port 8080 |
| 5. Check it | open `http://localhost:8080/health` | `{"ok":true,...}` |
| 6. Build the web app (once) | in a second terminal: `cd web`, `npm install`, `npm run build` | a `web/dist` folder; no backend restart needed |
| 7. Open the app | `http://localhost:8080/app2/` | the Welcome sheet, then Talk, Today, You, Activity |
| 8. Add the phone | first let Line onto the Wi-Fi: `HOST=0.0.0.0` and a random `APP_TOKEN` in `.env`, then restart (a network bind without a token is refused). Then scan the QR on `http://localhost:8080/` with the phone (same Wi-Fi, VPN off), tap "Open Line" | **You > Devices with access** lists the phone |
| 9. Pick where it acts | the **Act on** switch at the top of Talk: PC, Phone or Both | the dot is green for each device that is online |
| 10. PC bar (optional) | Windows: run `start_line.bat`. Any OS: open `http://localhost:8080/overlay?device=desktop` | a narrow bar; type or talk to it |
| 10b. Line as a desktop app (Windows) | create `desktop\.venv` (`pip install -r desktop/requirements.txt`), then `powershell -ExecutionPolicy Bypass -File desktop\install_shortcuts.ps1` | a **Line** icon (the swirly line) on the Desktop and in Start; opening it starts the backend with no console and shows Line bar in the top-right corner |
| 11. Android app (optional) | `cd android`, `gradlew assembleDebug`, install the APK, set the server address, or open `lineoss://pair?server=http://<pc-ip>:8080` | the app opens with the same memory |
| 12. Tests (optional) | `cd backend`, `python -m pytest -q tests` | all tests pass with every key blank |

Common problems:
- **Phone shows offline:** the phone and PC must be on the same Wi-Fi, with no VPN, and the app must be open. Re-scan the QR if the PC's address changed.
- **Port 8080 busy:** set `PORT` in `.env`, or stop the other copy.
- **Changes not showing:** backend code needs a restart; web code needs `npm run build`.
- **Never** commit `.env`; it is gitignored.

### URLs and ports
| URL | What |
|---|---|
| `http://localhost:8080/` | home page. It shows the pairing QR once Line is reachable on your Wi-Fi (`HOST=0.0.0.0` and an `APP_TOKEN`, below); on the default install it says so and explains the two lines to add |
| `http://localhost:8080/app2/` | the web app: Talk, Today, You, Activity (Trace and Evals on desktop) |
| `http://localhost:8080/overlay?device=desktop` | the PC notification bar as a web page (open it in a narrow window; on Windows `start_line.bat` runs it as a real always-on-top bar) |
| `http://localhost:8080/pair` | the phone-side pairing page (what the QR opens) |
| `http://localhost:8080/health` | health check |
| `:7880` / `:8081` | optional: LiveKit server and the live-voice worker (`backend/voice_agent.py`, own venv from `requirements-voice.txt`); not needed to review |

## 2. Test logins and user types

There are **no usernames or passwords**. The product is one person with several devices.
| User type | How to be one |
|---|---|
| Local owner | run the backend locally: it listens on 127.0.0.1, so only this computer reaches it and there is nothing to log in to |
| Hosted owner / tester | a hosted copy is protected by an access token carried in the link: `https://<host>/?token=<token>`. Each tester gets a private copy with its own empty data and its own token. |
| A new peer device | scan the QR on the home page, or open `/pair`; it joins the same agent. |
| First visit | a welcome sheet asks 2 to 3 light questions (name, what to call you, what you will use it for); it is saved as the profile. |

**Hosted copy:** https://44-243-106-87.sslip.io is the same code deployed on AWS with HTTPS. Its home page (QR, how to connect) is public; the app itself needs an access token that is not published here. To try every feature yourself, run it locally with your own `OPENAI_API_KEY` (section 1); without a key it runs in the mock mode described below.

## 3. Environment variables (`.env.example` lists them all)

The backend **starts and serves the UI with every key blank** (mock/offline mode, see below). Keys only switch on features.
| Variable | Needed for | Default / note |
|---|---|---|
| `OPENAI_API_KEY` | the full agent (answers, tools, memory questions) | **required for the agent**. Set `OPENAI_SMART_MODEL` and `OPENAI_FAST_MODEL` to a model your key can use, for example `gpt-4o-mini` (the example file names the hackathon's model) |
| `COMPAT_BASE_URL`, `COMPAT_API_KEY`, `COMPAT_SMART_MODEL`, `COMPAT_FAST_MODEL` | any OpenAI-compatible server instead of OpenAI (vLLM, Qwen, LM Studio) | set `LLM_PROVIDERS=compat` |
| `AWS_*`, `BEDROCK_*` | Claude on Bedrock instead | optional |
| `SARVAM_API_KEY`, `VOICE_PROVIDER=sarvam` | Telugu/Hindi/English speech to text and text to speech | optional; text chat works without it |
| `TAVILY_API_KEY` | web and news search with sources | optional; falls back to a basic metasearch |
| `EMAIL_ADDRESS`, `EMAIL_APP_PASSWORD` | read mail (and send with approval) through Gmail IMAP/SMTP | optional |
| `GROWW_API_KEY`, `GROWW_API_SECRET`, `GROWW_ORDERS_ENABLED=0` | Groww portfolio and market (orders stay off) | optional |
| `CALENDAR_ICS_URL` | read-only Google Calendar through its private iCal address | optional |
| `APP_TOKEN` | the access token (sent as `X-Equal-Token` or `?token=`) | **required** for `HOST=0.0.0.0`, a hosted copy and any phone. Line refuses to start a network bind without one |
| `PORT`, `DATA_DIR`, `PUBLIC_BASE_URL`, `SEED_DEMO` | server port, data folder, public address, demo data | `8080`, `backend/data` |

**Mock / offline mode (no keys):** the UI, welcome and profile, reminders and scheduled tasks, the Activity and Today pages, device pairing and the QR,
the approval cards, the Settings and Engines cards, greetings, "open a site" and the rule-based router all work. A request that needs the model returns the
plain message "No language model is connected ... Add OPENAI_API_KEY". `cd backend && python -m pytest -q tests` runs 151 tests with every credential blanked.

## 4. Step-by-step journeys (try these end to end)

Open the app at `/app2/` on your local server. Journeys 1, 2, 5, 6 and 7 work with no keys; 3, 4 and 8 need the model key.
1. **Profile:** the first time, the Welcome sheet appears: type a name and what to call you, press Continue. The bottom-left profile row now shows your name; open it to edit. Ask "who am I" (needs a key): it answers with your profile.
2. **Reminders:** type `remind me in 2 minutes to stretch`, open **Activity** and see it under Scheduled; type `move the stretch reminder to 10 minutes from now`. (With no key, add it from Activity > Scheduled by hand.)
3. **It asks instead of guessing:** type `play a kotlin video on youtube`. A card lists the top results as bars; pick one or press "Not now" (nothing plays without your choice). Type `what are the nearest restaurants`: it asks which area, because Line never stores or detects your location.
4. **Languages and numbers:** type `aidu vandalu rupayalu ante entha dollars` (a Telugu reply with 500) and `mujhe paanch sau rupaye ka hisaab batao` (a Hindi reply). Type `how is the stock market today` to see live steps with the Groww logo and named sources.
5. **Peers:** open `/` on the computer; scan the QR with a phone (or open `/pair` in a second browser). Tap "Open Line". In **You > Devices with access** both devices are listed. Use the **Act on PC | Phone** switch at the top of Talk to choose where actions happen.
6. **Memory:** type `remember that my codeword is mango`, then `what is my codeword`; open **You** to see the fact. Use **You > Memory updates > Update now**.
7. **Settings and engines:** **You > Engines** shows each part (model, speech, memory, browser), what runs on an API, what is self-hosted only, and what is planned.
8. **The bar:** open `/overlay?device=desktop` in a narrow window, type `how is the stock market today`, and watch the steps and the answer drop down. On Windows, `start_line.bat` runs it as the always-on-top bar.
9. **Android (optional):** build `android/` (`gradlew assembleDebug`), install it, set the server address in Settings (or open `lineoss://pair?server=http://<pc-ip>:8080`). Turn on the floating head in You > This phone; hold it 3 seconds to talk, tap to mute.

## 5. What is simulated, mocked or not finished

- **Self-hosted language model** is supported (any OpenAI-compatible server through `COMPAT_BASE_URL`) but not run here: there is no GPU in the project's cloud account. **Self-hosted speech and an end-to-end voice model are planned**, shown as "planned" in the Engines card.
- **Browser use and memory are self-hosted only** by design (they run on your own machine).
- **Phone control** (Android accessibility "phone hands") and the floating head need a real Android phone and the APK; they are not available in a browser. PC control (open any app, folder, file or setting; read a window's buttons; click and type) comes from Windows-MCP, which the backend starts on Windows through `uv` (`PC_CONTROL=0` switches it off). It does not work when the backend runs in the cloud, and it does not yet catch a message sent by clicking Send in a chat app.
- **The PC bar** as an always-on-top window is Windows only; the same page works in any browser.
- **Groww** reads need your API keys and live prices need live-data access; orders are off by default and always need approval. **Google Calendar is read-only.**
- **Agent to agent between different people** is the roadmap. Inside one harness, the supervisor and role agents are real.
- **Seeded demo data** (`SEED_DEMO=1`) is invented. A hosted tester copy is empty until you use it.
- **Per-user accounts** inside one copy are not built: each tester gets a separate copy instead.
- **Latency:** one measured request about 8 s (model 1.8 s, two tools in parallel 3.0 s, answer 3.0 s); live voice 7 to 8 s to first audio.

## 6. How it works (architecture)

```
 phone app + floating head ─┐
 PC bar (Line bar) ─────────┼──►  HARNESS (FastAPI, one process you host)
 web app / live voice ──────┘        │
                                     ├─ router        rules, ~1 ms, no model: "open YouTube", "cancel", greetings
                                     ├─ agent loop    one tool-calling loop over the MCP tools; the model decides WHAT,
                                     │                plain code decides HOW (schema-validated arguments, retries only
                                     │                for read-only tools, loop/step/time limits, placeholder guard)
                                     ├─ supervisor    plans a DAG of role agents, max 3 at once
                                     ├─ approvals     futures only the user's tap resolves; silence = cancel
                                     ├─ policy        recipient rules, memory quarantine of injected text, Groww gates
                                     ├─ memory        SQLite + full-text + embeddings; two-speed consolidation
                                     └─ devices       who is online; "Act on PC | Phone" decides where tools run
              ┌───────────────────────────┴───────────────────────────┐
         API services                                          your own machines
   OpenAI · Sarvam · Tavily · Groww · Gmail                 phone hands (Android accessibility) · PC browser
```
**One request:** `POST /api/v1/tasks` (every surface uses it) → router (certain commands) or the agent loop → tools in parallel → an approval card if the action sends or pays → answer spoken and steps shown. If the server restarts, safe interrupted tasks resume once; anything with side effects is never repeated.

**Safety (enforced in code, not prompts):** reads are free; anything that sends a message or moves money waits for an explicit Yes and silence cancels; the agent cannot call a tool with an invented value (`<name>`, `example.com`); text from mail or web pages is untrusted and quarantined if it reads like an instruction; location is never stored; the API answers this computer only unless you ask for more, and a network bind needs its token (the home page QR carries it only to a viewer who already has it); a request from any other website is refused, with or without the token; tests never touch real accounts.

### Repository layout
| Path | What |
|---|---|
| `backend/app/` | the harness: `agent.py`, `router.py`, `supervisor.py`, `approvals.py`, `policy.py`, `memory.py`, `mcp_tools.py` + `tools_ext.py` (tools), `voice.py`, `devices.py`, `schedules.py`, `pair.py` (home page and QR), `profile.py`, `clients.py` |
| `backend/voice_agent.py` | optional LiveKit live-voice worker |
| `backend/tests/`, `backend/eval/` | 151 tests; evals (memory, red-team, intent, agent decisions) |
| `web/` | React app (Vite), built to `web/dist` |
| `desktop/` | "Line bar" PC bar (pywebview) and `line_cloud.ps1` |
| `android/` | Kotlin app: WebView, native bridge, floating head, phone hands |
| `deploy/` | AWS Docker stacks: `publish.py --host IP --domain NAME.sslip.io [--tester NAME] [--rotate-token]` |

**Engines:** language model: OpenAI today, or Bedrock, or any OpenAI-compatible server; speech: Sarvam or OpenAI; memory: local SQLite (Postgres staging); browser: the PC's Chromium or AWS AgentCore.

## 7. Context for reviewing agents (read this to understand the product without guessing)

### The idea in plain words
A person in India lives across a phone, a PC and many apps, and speaks Telugu, Hindi and English in the same sentence. They want one assistant that knows them,
works on both devices, and does not need their passwords handed to a cloud machine. Line is that assistant: one agent you host, with your devices as its peers.
It reads and answers, sets reminders, finds things, and acts on the phone or PC, and it **asks before it does anything that cannot be undone**.

### Key terms
| Term | Meaning here |
|---|---|
| Peer | a device (phone, PC, laptop) that is signed in to the same agent: it can ask, and the agent can act on it |
| Harness | the one backend process (FastAPI) that runs the agent, tools, memory, approvals and devices |
| Router | a rule engine (~1 ms, no model) that handles certain commands such as "open YouTube", "cancel", greetings |
| Agent loop | one tool-calling loop over the MCP tools; the model decides **what** to do, plain code decides **how** (validation, retries, limits) |
| Role agents | a supervisor plans a small team (memory, research, browser, web job, phone, document, email, comms, reminder) that runs in parallel (max 3) |
| Approval | a card only the user's tap can resolve (sends, payments, choices); silence means cancel |
| Act on PC / Phone | the switch at the top of Talk that decides which device actions happen on |
| Line bar | the PC notification bar (always on top on Windows; the same page is `/overlay`) |
| Floating head | the Android bubble over other apps: hold 3 s to talk, tap to mute |
| Tester copy | a separate container with its own empty data, link and token (`deploy/publish.py --tester NAME`) |
| Engines | the model, speech, memory and browser parts, each on an API or self-hosted |

### Touch points (what each surface is for)
| Surface | Where | What you can do |
|---|---|---|
| Home page | `/` | public landing page with the pairing QR |
| Phone pairing | `/pair` | what the QR opens: "Open Line" in the browser, or connect the Android app |
| Web app | `/app2/` | **Talk** (chat, mic, Act on switch, pick-one cards), **Today** (agenda and what needs you), **You** (profile, memory facts, memory updates, devices with access, engines), **Activity** (live steps, scheduled reminders and tasks, approvals); **Trace** and **Evals** are developer pages |
| PC bar | `/overlay?device=desktop` | compact bar: type or talk, see steps and the answer drop down, approve or decline |
| Android app | `android/` | the same web app in a WebView plus native microphone, phone hands (accessibility), notifications, the floating head |
| Live voice | LiveKit (optional) | a spoken call with the agent |
| Hosted | the live URL | the same code on AWS behind HTTPS |

### The tools the agent can call (49, over MCP)
- **Know and remember:** `ask_memory`, `remember`, `about_me`, `update_about_me`, `update_profile`, `update_memory`, `session_recap`, `recent_activity`, `whats_due`, `pending_tasks`
- **Time:** `add_reminder`, `schedule_task`, `list_schedules`, `cancel_schedule`, `reschedule`, `my_calendar`, `change_calendar_item`, `add_todo`
- **The world:** `search_web`, `world_news`, `read_page`, `market_today`, `nearby`, and Groww: `groww_portfolio`, `groww_price`, `groww_orders`, `groww_place_order`, `groww_cancel_order`
- **Mail and messages:** `read_inbox`, `summarize_inbox`, `message_someone` (always asks first)
- **Devices:** `open_site`, `open_on_laptop`, `open_on_phone`, `do_on_device`, `do_on_phone`, `read_phone_screen`, `send_link_to_laptop`, `send_link_to_phone`, `my_devices`, `play_video` (shows the top results and plays only the one you pick), `play_latest_video`, `youtube_link`
- **Jobs and asking:** `run_task` (a team of role agents), `browse_in_background`, `do_pending_tasks`, `task_status`, `answer_approval`, `ask_user` (2 to 3 options or one short question)

### Verify without a browser (API journeys)
Add `-H "X-Equal-Token: <token>"` only for a hosted copy. Replies are JSON.
```bash
curl localhost:8080/health                                   # {"ok":true,"llm":[...],"voice":...}  (llm is [] with no key)
curl -X PUT localhost:8080/api/v1/profile -H 'content-type: application/json' -d '{"name":"Ada","call_me":"Ada"}'   # returns the saved profile
curl localhost:8080/api/v1/profile                           # {"name":"Ada","call_me":"Ada","city":"","work":"","about":""}
curl -X POST localhost:8080/api/v1/tasks -H 'content-type: application/json' -d '{"instruction":"hello","source":"text"}'   # result.spoken = a greeting (no key needed)
curl -X POST localhost:8080/api/v1/devices/hello -H 'content-type: application/json' -d '{"device":"phone","info":{"model":"test"}}'
curl localhost:8080/api/v1/target                            # {"target":"","online":{"desktop":false,"phone":true}}  (a peer is now online)
curl localhost:8080/api/v1/providers                         # the Engines map: each part, API vs self-hosted, ready or planned
curl localhost:8080/api/v1/clients                           # devices that have used this server
curl localhost:8080/api/v1/schedules                         # reminders and scheduled tasks
curl 'localhost:8080/api/v1/approvals?status=pending'        # open question cards
# resolve one:  POST /api/v1/approvals/<id>/decision  {"approved":true,"choice":"<option id>"}   or {"approved":false}
```
With an `OPENAI_API_KEY`, `POST /api/v1/tasks` with `"remind me in 2 minutes to stretch"` returns a spoken confirmation and the reminder appears in `GET /api/v1/schedules`.

### What you should see (expected results)
- **Before a profile:** "who am I" answers that it does not know your name yet. **After** saving a profile it answers with it, because the profile is stored in memory and added to every request.
- **`aidu vandalu rupayalu ante entha dollars`** → a Telugu answer in which the amount is exactly 500. **`mujhe paanch sau rupaye ka hisaab batao`** → a Hindi answer with 500.
- **`play something relaxing on youtube`** → a pick-one card with the top results plus "Show all results"; nothing opens until a choice is made. **`what are the nearest coffee shops`** → a card asking which area (it never guesses a location).
- **Anything that sends or pays** → an approval card first; "Not now", silence or a timeout cancels it.
- **No key:** requests that need the model return "No language model is connected ... Add OPENAI_API_KEY"; everything listed under mock mode still works.

### Design decisions (and why)
- **Code decides how, the model decides what:** arguments are schema-validated, only read-only tools retry, there are loop, step and time limits, and an invented value (`<name>`, `example.com`) is blocked and turned into a question. This keeps a creative model from doing unsafe or silly things.
- **Approvals are futures only a tap can resolve:** safety does not depend on a prompt. Silence cancels.
- **Location is never stored or detected:** "nearby" asks the user, and uses a saved city only if the user typed one.
- **One hosted copy per tester:** one shared token would give everyone one memory, so each person gets their own container and data.
- **Peers, not a mesh:** the devices connect to a harness you host. A true network of different people's agents is the roadmap.
- **Language is a code-level lock:** the reply language follows the current message, spoken numbers are converted to digits before the model sees them, and speech-to-text is never trusted on silence or implausible text.
- **Two-speed memory:** nothing is embedded during a live call; afterwards memory is indexed, summarised and acted on, and edited facts supersede old ones while history is kept.

### Data and privacy
Everything lives in one SQLite database under `DATA_DIR` (tables include memories, profile, tasks, approvals, schedules, devices, clients, sessions). Secrets live only in `.env`
(gitignored) or the host's environment. SMS and call-log sync are off by default; Groww orders are off by default; the home page QR carries no token.

## 8. Working notes (for contributors and coding agents)

- Several editors can work in this tree at once: re-read a file before editing it, commit often, do not revert changes you did not make.
- Many files use CRLF; on Windows write multi-line Python to a file rather than a quoted heredoc.
- After backend edits restart the backend (and the voice agent for `voice_agent.py`, `voice.py`, `lang.py`).
- Never put keys in chat, code, logs or commits. Zomato's official MCP forbids third-party apps: do not integrate it.
