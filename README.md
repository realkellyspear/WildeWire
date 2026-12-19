<p align="center">
  <img src="assets/wildewire_social_preview_bl.png" width="1280" alt="WildeWire Banner" />
</p>

# WildeWire

Put down the credit card. You do NOT need to pay $129 a month for some bloated enterprise SEO dashboard just to figure out what real people are actually searching for on the internet.

I built WildeWire because I write articles for a living, and every single "keyword research" tool out there either locks the useful data behind an insane monthly subscription, forces you to create an account just to look at three words, or buries you in fake "difficulty scores" that do not mean anything. I build with regular people in mind. Especially independent writers, Substack folks, and investigative journalists who just want honest search signals without handing their wallet or their story ideas over to a corporate cloud.

WildeWire is a free, open-source, local-first desktop app and Python command-line tool that pulls live search intent straight onto your own machine. ZERO paid APIs. ZERO subscriptions. ZERO accounts. Everything stays right on your hard drive where it belongs.

## What It Actually Looks Like

<p align="center">
  <img src="assets/screenshot1.png" alt="WildeWire Live Search for Local LLM" width="48%" />
  &nbsp;
  <img src="assets/screenshot2.png" alt="WildeWire Live Search for microplastics" width="48%" />
</p>

On the left is a live sweep for "Local LLM" (1,434 hits saved and 161 duplicates merged in one run). On the right is an investigative sweep for "microplastics" (1,361 hits saved, 200 duplicates merged, and 50 Hacker News threads pulled in alongside Google, YouTube, Bing, Trends, and Wikipedia).

## How It Works Under the Hood

OK first of all, you do not need to know how to code to use this. You type a topic into the box, hit **Snipe**, and WildeWire goes out and listens to six live public sources at once: Google Suggest, YouTube Suggest, Bing Suggest, Google Trends RSS, Wikipedia Pageviews, and Hacker News Algolia. It also runs an automatic A through Z expansion (unless you check the fast scan box) so you see the exact real-world questions people are typing into search bars right now.

Every single hit gets saved locally into a portable SQLite database (basically a single, self-contained file called `radar.db` sitting right on your computer) with FTS5 full-text search and RapidFuzz deduplication (a smart text matcher that merges near-identical phrases so you aren't staring at the same question phrased five slightly different ways). It also paces itself with built-in rate limiting, local caching, and a 3-strike circuit breaker so it behaves like a polite guest on the internet instead of getting your IP hammered.

Once the results land in the sortable table, you can click any column header to sort by rank, score, engine count, or total hits. When you find the angles you want to write about, hit **Export** to save a clean, styled HTML report, a Markdown file, or a CSV spreadsheet, or just click **Copy Markdown** and paste the whole brief straight into your notes.

## Optional Local AI Triage (Totally Up to You)

Here is the fun part. WildeWire works 100% on its own in **Live Search** mode with zero AI required. If you do NOT run local AI models, you never have to touch a single setting.

If you DO run local models on your own rig (hi, that's me), you can flip the switch in the top right corner to **Live Search + AI** and click the little gear icon to point WildeWire at any local OpenAI-compatible server. It defaults to GHoSt Terminal at `http://127.0.0.1:5555/v1`, and works right out of the box with llama.cpp (`127.0.0.1:8080/v1`), LM Studio (`127.0.0.1:1234/v1`), Ollama (`127.0.0.1:11434/v1`), or KoboldCPP (`127.0.0.1:5001/v1`). And if you forget to turn your model server on, WildeWire won't crash on you. It just shrugs and falls back to pure live search signals automatically.

## Getting Started

If you are on Windows and have never looked at a line of code in your life, skip Python completely. Head over to the [Releases](https://github.com/realkellyspear/WildeWire/releases) page, download `WildeWire.exe` (or grab the `WildeWire-v1.0.0-win64.zip` bundle), and double-click it. That's it. You're in.

If you prefer running from source or want the Python CLI (command-line interface) in your terminal, clone the repo and install it with the GUI extras:

```bash
pip install -e ".[gui]"
wildewire-gui
```

You can also drive the entire pipeline straight from your terminal without opening the desktop window. Run a full sweep with `wildewire snipe "your topic" --no-llm`, or call the individual stages (`scan`, `dedup`, `triage`, `report`, and `status`) whenever you want to script your own workflow.

## Built by Wilde Mind Press

WildeWire is part of the local-first toolkit built at [Wilde Mind Press](https://wildemindpress.com) to pull independent writers and builders off rented corporate platforms. Use it, break it, fork it, and turn real search curiosity into stories people actually want to read.

If you take it for a spin, find a weird bug, or have a collector you wish it supported, open an issue and tell me about it. Honestly, I want to hear what you're building and writing with it.
