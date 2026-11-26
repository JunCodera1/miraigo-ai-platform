# Integration Roadmap (AI platform ↔ apps)

| Step | What | Who/where | Done when |
|---|---|---|---|
| I-1 | Run platform locally next to backend (`:8090`) | dev | `/health/ready` ok — DONE 2026-11-14 |
| I-2 | Valid-token check against real backend | user runs `curl -H "Authorization: Bearer $TOKEN" localhost:8090/api/v1/models` | 200 with model list |
| I-3 | Copy `examples/expo/ai-client.ts` into app, add `EXPO_PUBLIC_AI_BASE_URL` | APP (needs approval: changes app) | typecheck clean |
| I-4 | First screen: pronunciation practice on grammar examples (`sentenceJp` + `audioUrl` already in BE) | APP | record → score → per-word issues on emulator |
| I-5 | Furigana/reading toggle using `/language/analyze` on lesson/grammar text | APP | |
| I-6 | Deploy: compose service next to backend on EC2, reverse proxy `/ai/` with WebSocket upgrade | ops | prod `/health/ready` |
| I-7 | Persist pronunciation results for personalisation (BE table or AI DB) | decision | D-entry recorded |
| I-8 | LLM features (grammar correction, explanations) | platform | eval set + API key |

Rules: the app is not changed without approval (I-3/I-4); the backend is a shared repo that deploys on
push — no BE change is needed for I-1..I-6.

## YouTube shadowing (2026-11-26)
- Platform branch `feat/youtube-captions`: `GET /api/v1/youtube/captions` (off unless `JAI_YOUTUBE_CAPTIONS_ENABLED=true`; unofficial `youtube-transcript-api`, against YouTube's Terms — user chose this for personal study; do not ship it in a published app without revisiting).
- App branch `feat/youtube-shadowing` (on top of `feat/ai-platform-integration`): `/practice/youtube`, IFrame player in a WebView, synced caption list, segment replay with auto-stop, per-line recording + pronunciation score, furigana via `language/analyze`.
- Verified on an Android emulator with a video that has manual Japanese captions: playback, furigana, auto-stop at segment end, record → platform → "no speech" message (silent emulator mic), link validation. NOT verified: a real voice score on a phone, auto-generated captions merging on a real video, videos that block embedding, iOS, web (not supported).
- 2026-11-26: link pasting replaced by a channel browser (`GET /api/v1/youtube/channels[/{id}/videos]`, public RSS, list in `services/youtube/channels.yaml`; 4 channels checked for Japanese captions that day). Caption cleaning removes inline readings like 自体（じたい), which would have been expected twice by pronunciation scoring.
- 2026-11-26: the spoken part of the current line is marked yellow (app `features/youtube/utils/highlight.ts`). Captions only time whole lines, so the position is **estimated** from morae (readings from `language/analyze`) and may drift around pauses. Checked on the Android phone with one manual-caption video, furigana on and off.
- 2026-11-26: shadowing screen redesigned after a user-supplied reference (app branch `feat/shadowing-layout`): large current line under the player (not over it), translation, search, A-B repeat, channel playlist. Translation = the video's own human-made Vietnamese captions (platform branch `feat/youtube-translation`); Speak Japanese Naturally has them, EASY JAPANESE PODCAST does not, and YouTube auto-translate only offered `en`. Checked on the Android phone; voice scoring on this screen still not tried with a real voice.
