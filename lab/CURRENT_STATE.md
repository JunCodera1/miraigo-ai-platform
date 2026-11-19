# Current State (cập nhật 2026-11-15)

## Đã xong [V]
- Endpoint: `/speech/transcribe` (JSON/SRT/VTT), `WS /speech/stream`, `/pronunciation/evaluate` (mora v0, tuyến model riêng D-016), `/language/analyze`, `/models`, `/health/live|ready`, `/admin/usage`.
- 104 test pytest xanh (2 dùng model thật nếu có), ruff sạch, `docker compose up` với `.env.example` healthy (read-only, models `:ro`).
- Đo: E-001 ASR (SenseVoice 8.5 % CER), E-002 độ khắt khe chấm phát âm, E-003 kiểm tra sống — `EXPERIMENT_RESULTS.md`.
- Client Expo (`examples/expo/ai-client.ts`) chạy thật bằng Node + typecheck trong app; client Dart chạy thật.
- 2026-11-15: tách thành repo riêng (D-017, public), commit trên `main`, chưa push (chờ `gh auth login`).

- 2026-11-19: E-004 — bộ test phát âm tổng hợp (VOICEVOX): v0 chỉ bắt ~50–60 % lỗi, ASR "sửa giùm" 25–35 % (D-018). VOICEVOX chạy bằng `docker run -p 127.0.0.1:50021:50021 voicevox/voicevox_engine:cpu-ubuntu20.04-latest` (image 2,7 GB, đã tải).

## Chưa làm / chưa kiểm
Token hợp lệ thật (A7), LLM, TTS, pitch accent, giọng người học, tải đồng thời, GPU, triển khai EC2, CI.

## Môi trường
- Venv: `~/.local/share/japanese-ai-platform/venv` (Python 3.14, cài editable từ repo này). Model ~1.7 GB, FLEURS, báo cáo eval cũng ở đó.
- Chạy: `~/.local/share/japanese-ai-platform/venv/bin/japanese-ai` (cổng 8090). Backend MiraiGo: `../miraigo-be` qua Docker :8080.
- Container prototype cũ `miraigo-ai-server` (:8000) — không dừng, không prune (checkpoint LID chỉ có trong image).

## Bước kế
A11 (phát âm v1, đo bằng E-004), A16 (push, cần `gh auth login`), A7, A8.
