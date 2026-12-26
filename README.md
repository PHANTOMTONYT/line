<p align="center"><img src="docs/media/line-logo-circle.png" alt="Line" width="110"></p>

# Line Agent: say it, your PC does it

<p align="center"><a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green.svg" alt="MIT License"></a> <img src="https://img.shields.io/badge/platform-Windows%2010%2F11%20%2B%20Android-blue.svg" alt="Windows and Android"> <img src="https://img.shields.io/badge/open%20source-yes-black.svg" alt="Open source"></p>

**Line is an open-source, Skydive-style voice agent for your Windows PC and your Android phone** (an alternative to ChatGPT Skydive, which is macOS only). Say *"Hey Line, open YouTube, GitHub and Maps, and open the calculator"* and the windows open and arrange themselves in quarters in about two seconds. It runs on your own machine, works with the apps you are already signed in to, and asks before it sends or pays for anything.

<p align="center"><img src="docs/media/hero.gif" alt="Line opening YouTube, Premiere Pro and a calculator from one sentence" width="100%"></p>

<p align="center">
<a href="docs/media/line-motion.mp4"><b>Watch: Line in 25 seconds (animation)</b></a><br>
<a href="docs/media/line-demo-youtube-premiere-calculator.mp4"><b>Watch: play a video, edit, calculate (15 s)</b></a> &nbsp;·&nbsp;
<a href="docs/media/line-demo-calculator-first.mp4"><b>Watch: calculator first, then the rest (15 s)</b></a>
</p>

## Install in one step

**Let your coding agent do it** (Claude Code, Codex, Cursor, any agent that can run commands). Paste this:

> Clone https://github.com/iamsaipreetham/line and follow the section "If you are a coding agent asked to install Line" in AGENTS.md. Ask me for any key you need, never print keys, and tell me when Line is running.

**Or do it yourself** (Windows 10/11, Python 3.11+):

```bat
git clone https://github.com/iamsaipreetham/line
cd line
install.bat
```

It builds the environments, creates your settings file, puts a **Line** icon on your Desktop and starts Line. After that, double-click **Line** on the Desktop. You will see a small bar at the top right of your screen (or a round glowing orb, if you pick that in the app).

## What to say

| Say | What happens |
|---|---|
| *Hey Line, open YouTube, GitHub and Maps* | three windows open and tile into quarters |
| *open the calculator and search 30 plus 44* | the calculator opens and types it: **74** |
| *open 4 browsers, top left YouTube, top right GitHub, bottom left ChatGPT, bottom right Instagram* | four windows in exact quarters, each with its page |
| *move YouTube to the top right* | that window moves there (the one already there swaps places) |
| *open Premiere Pro* / *open CapCut* / *open camera* | opens the installed app, not a website |
| *search pizza on Maps* / *play lo-fi on YouTube* | opens the results |
| *open Zomato on my phone* | the same sentence can reach your Android phone |

Chain as many as you like in one breath: *"open YouTube, GitHub and Maps, open the calculator and search 30 plus 44, and open Zomato on my phone."* These commands are handled by plain rules, with no model call, so they take 2 to 4 seconds in total. Anything more open-ended ("summarise my mail", "remind me at 6") goes to the language model.

## Add your keys (inside the app)

Line works the moment it starts, but it needs your own API keys for the parts that think and talk. **You paste them in the app, not in a file:** open Line, go to **You → API keys** (the installer opens it for you; direct link `http://localhost:8080/app2/#you`).

1. Pick the **type** from the drop-down: OpenAI, Sarvam, Tavily, Gmail or Google Calendar. Or choose **＋ Add your own type** to connect any OpenAI-compatible model server (OpenRouter, Groq, vLLM, LM Studio) by name, base URL, model and key, or to save any other API key under a name.
2. Paste the key and press **Save & test**. Line checks it with the provider, tells you if it is wrong or expired, saves it on this computer only (`backend/data/keys.json`, never committed) and starts using it at once, with no restart.

| Type | Gives you | Get it |
|---|---|---|
| OpenAI | open-ended requests, the agent team, memory, research, the browser agent | platform.openai.com/api-keys |
| Sarvam | talking to Line: speech to text and text to speech in Telugu, Hindi and English ("Hey Line") | dashboard.sarvam.ai |
| Tavily | web and news search with sources | app.tavily.com |
| Gmail app password, Calendar address | mail and calendar (optional) | shown in the app |
| Your own type | any OpenAI-compatible model server, or any named key | your provider |

The list under the form re-checks the keys you already have, so an expired one shows in red. With no keys Line still opens, tiles and moves your apps, because those commands are plain rules.

## Privacy and safety

Line works on the devices you already own, so there is nothing to log in to again and your data stays on your machine and your own server. Anything that sends a message or moves money waits for your explicit Yes; silence cancels. Keys live only on your computer (`backend/data/keys.json` or `.env`), never in git, and the Setup page only accepts changes from your own machine.

## Built by

**Sai Preetham**, who builds voice agents and is learning Rust in public.

[LinkedIn](https://www.linkedin.com/in/saipreethamnoman) · [Instagram @quant.kid](https://www.instagram.com/quant.kid) · [GitHub](https://github.com/iamsaipreetham)

## More

Questions about Skydive alternatives on Windows, speed, privacy and keys are answered in the [FAQ](docs/FAQ.md). Licensed under the [MIT License](LICENSE): use it, change it, ship it.

The full overview, architecture and developer notes are in [docs/OVERVIEW.md](docs/OVERVIEW.md) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Windows 11 is the supported PC; the Android app is optional.
