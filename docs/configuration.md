# Configuration

[Back to the README](../README.md)

- [Local models](#local-models)
- [Privacy and network modes](#privacy-and-network-modes)
- [Voice requests](#voice-requests)
- [Costs and limits](#costs-and-limits)
- [Environment variables](#environment-variables)

## Local models

The home page's **Models** card switches between **Local · this computer** and **Online · OpenRouter**.

**Local** needs [Ollama](https://ollama.com) installed and running; no API key. The model boxes list four
recommended models, the same on every computer:

| Model | Downloaded as | Download |
|---|---|---|
| **Inkling 2 Mini** (26B, 5.4B active) | the largest build of `bartowski/Inkling-2-Mini-GGUF` that fits your GPU (without an NVIDIA GPU you pick the build) | about 19 GB at Q4_K_M |
| **Qwen 4** (35B, 3B active) | `qwen4:35b-a3b` from the Ollama library | 37 GB |
| **Muse Glimmer** (30B) | `muse-glimmer:30b` from the Ollama library | 18 GB |
| **Gemma 4** (12B) | `gemma4:12b` from the Ollama library | 8 GB |

Pick one: if it isn't on this computer yet, *Download* fetches it and tests that it writes text. A copy that is
already installed is recognised by name (another size of the same model counts too), so it is used straight away.

Other models already in Ollama are not listed. To use one, or any other model, type it under *Add a model by name*
(the examples under the box fill it in for you). It is selected if it is installed, otherwise downloaded
automatically, and it stays in the list in this browser (the ✕ under the box takes it off the list; it stays in
Ollama):

| You type | What happens |
|---|---|
| An Ollama name: `gemma4:26b`, `gemma4:e4b` | Ollama downloads it from [its library](https://ollama.com/library) |
| A Hugging Face model name or link: `unsloth/gemma-4-12b-it-GGUF`, `https://huggingface.co/meta-models/Muse-Glimmer-30B-GGUF` | The largest build that fits your GPU is picked (Q4_K_M without an NVIDIA GPU) and Ollama downloads it |
| A Hugging Face name with a build: `unsloth/gemma-4-12b-it-GGUF:Q4_K_M` | That build is downloaded |

The Hugging Face repo must contain GGUF files (its name usually ends in `-GGUF`). *Pick a build from Hugging Face*
lists every build with its size, to choose one yourself. On the command line: `paperscriptor pull
unsloth/gemma-4-12b-it-GGUF`, `--writer ollama/gemma4:12b`, and `paperscriptor models` to list what is installed. With a local writer,
Careful mode double-checks with the same local model, so your material stays on your computer.

**Online** lists no models until you add some: type an OpenRouter id such as `openai/gpt-oss-120b` under *Add a model
by name* (it is saved in the browser; click it under the box to remove it). The OpenRouter key is only sent in this
mode. In the editor's chat, the model picker shows both sections; *Other model…* takes any name, and a name without a
`/` is treated as an Ollama model.

The command line keeps its own defaults (`--writer`, `--search`): `openai/gpt-6-luna` and `inkling-2-small` on
OpenRouter.

Local models cost nothing but need a capable machine. 14B+ models work best for writing; smaller ones are fine for
quick edits.

## Privacy and network modes

Everything is stored in `runs/` on your machine. With cloud models your text goes to OpenRouter (and the model
you pick); with Ollama models on this computer it stays here. The reference check sends only paper titles
and DOIs to Semantic Scholar, OpenAlex and Crossref. API keys are never written to the run folder, its log or the exported `.zip`.

**Local models and offline mode are not the same thing.** A local model keeps the writing on your computer, but the
app can still use outside services: the reference check (Semantic Scholar, OpenAlex), the retraction check (Crossref), web search, the model price
list, reading runs from W&B, the draw.io editor and downloads. **Offline mode** turns all of them off and allows only models on this computer
(`OLLAMA_URL` must point to `127.0.0.1` or `localhost`).

| Network mode | What is allowed |
|---|---|
| `cloud` (default) | Everything above, as in earlier versions |
| `hybrid` | Models on this computer, plus the services you name: `remote_models`, `literature`, `crossref` (retractions), `web_search`, `prices`, `trackers` (W&B), `drawio` (the diagram editor), `downloads` |
| `offline` | Only models on this computer. No reference check, web search, price list, W&B, draw.io editor, or downloads of models, tools or LaTeX packages (Tectonic uses only packages it downloaded before) |

Choose the mode under Settings > Network, with `paperscriptor --offline ...` or `--network hybrid --allow
literature`, or with `PAPERSCRIPTOR_NETWORK` in `.env`. Settings that need an outside service are refused with an
explanation; nothing falls back to the cloud. `paperscriptor network` shows what is sent where.

Two things the modes can't control: MiKTeX can download missing LaTeX packages by itself (turn this off in MiKTeX
Console), and the editor page loads its code editor, PDF viewer and math fonts from cdnjs.cloudflare.com and its
text font from Google Fonts (no paper data is sent, but without internet they don't load).

## Working together on your network

To let a colleague on the same network (office or home Wi-Fi) work on your papers, add to `.env`:

```ini
HOST=0.0.0.0
SHARE_PASSWORD=choose-a-password
```

Restart the app. It prints the address to give them, such as `http://192.168.1.20:8000`; they sign in once with
the password. Windows asks once whether to allow the app through the firewall: allow it on private networks. The
app won't start with `HOST` set and no password, since it has no accounts and could otherwise be used by anyone on
the network, including your OpenRouter key. To reach it from outside your network, use a private network tool such
as Tailscale rather than opening the port to the internet.

While you both have a paper open:

- The Files panel shows who else is there and which file each person has open. Each person enters a name once.
- Changes saved by the other person, or made by the chat, appear in your editor within a few seconds. If you have
  unsaved edits, they are merged when you save: edits to different lines are combined. If you both changed the same
  lines, the app asks whether to save your version; theirs stays in the version history.
- Edits show up after each save, not as you type, so it works best when you work on different sections.
- **Clear** in the chat removes the conversation for everyone. Files and versions stay.

## Voice requests

Press the microphone in the chat and say what to change. Speech is turned into text by a local Whisper model
([faster-whisper](https://github.com/SYSTRAN/faster-whisper)); the first press offers a one-time setup. Set
`WHISPER_MODEL` in `.env` to use a model you already have (a faster-whisper folder), otherwise a
`models/**/faster-whisper-large-v3` folder next to the app is used, or `large-v3` is downloaded once.

## Costs and limits

| | `gpt-6-luna` (default writer) | `claude-sonnet-5.5` | `ollama/...` (local) |
|---|---|---|---|
| Full paper | ~$0.08 | ~$1.00–1.50 | free |
| Chat edit | ~$0.001 | ~$0.02 | free |

Paper search uses `inkling-2-small` by default. Higher reasoning effort means more output tokens and a higher cost;
`--reasoning none` is the cheapest. Reference checks are free.

Built-in limits keep costs predictable: at most **20 paper searches** (the most important first), web search
**off** by default (turn it on for newer papers, about $0.25 more), and a **$1 spending limit** per paper that
stops optional steps: no new search or review starts once it is reached. All three can be changed in Settings or with `--max-searches`, `--web` and `--budget`.

## Environment variables

Set in `.env` (copy `.env.example`):

| Variable | Purpose |
|---|---|
| `OPENROUTER_API_KEY` | Your OpenRouter key (cloud models only) |
| `SEMANTIC_SCHOLAR_API_KEY` | **Recommended.** Without it, reference checks share a busy public limit ([free key](https://www.semanticscholar.org/product/api)) |
| `OPENALEX_API_KEY` | **Recommended.** Raises the backup database's small free daily limit ([free key](https://openalex.org/settings/api)) |
| `CROSSREF_MAILTO` | Optional: your email address, for Crossref's faster queue. It is sent only to Crossref, and only when you set it |
| `OLLAMA_URL` | Local Ollama server (default `http://127.0.0.1:11434`) |
| `PAPERSCRIPTOR_NETWORK` | `offline`, `hybrid` or `cloud` (default `cloud`) |
| `PAPERSCRIPTOR_ALLOW` | Hybrid mode: the services to allow, comma-separated (`remote_models,literature,crossref,web_search,prices,trackers,drawio,downloads`) |
| `OLLAMA_NUM_CTX` | Context window of local models in tokens: the prompt, the model's thinking and its answer must all fit. Default: 65536 on a GPU with 40 GB or more, else 32768. If a thinking model (Inkling 2 Mini, Qwen 4) fills it while thinking, the app asks once more with thinking off, then explains the error |
| `OLLAMA_NUM_PREDICT` | Longest reply of a local model in tokens, thinking included. Defaults to 8192 per chat turn and 16384 while writing a paper. |
| `WHISPER_MODEL` | Voice requests: a faster-whisper model folder or name (default: found next to the app, else `large-v3`) |
| `PORT` | Web app port (default 8000) |
| `HOST` | Where the app listens: `127.0.0.1` (default, this computer only) or `0.0.0.0` to share it on your network ([details](#working-together-on-your-network)) |
| `SHARE_PASSWORD` | Required when `HOST` shares the app: the password others sign in with |
| `PAPERSCRIPTOR_HOME` | Where `runs/`, `tools/` and `.env` live (default: the repo folder) |

The editor has its own effort setting. **Default effort** requests no thinking from Inkling 2 Mini
and low effort from other local models. Explicit editor settings take precedence. For short efforts,
the editor interrupts a stream after 4096 characters of thinking alone. If thinking was enabled, it
tries again with thinking off. If tools stall before any changes, the editor can retry using text edits
with the same model. The main file controls which document compiles. You can name other files in chat.
