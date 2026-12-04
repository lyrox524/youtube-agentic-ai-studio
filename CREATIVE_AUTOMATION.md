# YAAS Creative Automation Add-on

This customized build preserves the upstream YAAS project and adds an animated-story workflow.

## Daily workflow

1. At the configured local time (default 09:00), while `gui.py` is running, DeepSeek generates exactly 10 story concepts.
2. Gemini evaluates those concepts and selects one. The selection appears on the Home screen; no production begins until you approve it.
3. Approval starts the existing YAAS production pipeline in animated-story mode. Gemini writes a 9-part narration/story structure using the SQL character bible.
4. When Cloudflare credentials are configured and the image provider is set to Cloudflare, FLUX.2 Klein 9B generates each scene image, using the saved character reference image when available. If FLUX fails, the existing stock-image chain remains as a fallback.
5. Edge TTS creates narration and subtitles. The default voice is `en-US-ChristopherNeural`, with the existing speed and pitch adjustments.
6. If a Shotstack key is configured, scene images and narration are uploaded through Shotstack Ingest and rendered in the cloud with gentle zoom/pan effects and soft fades. Otherwise the original local MoviePy renderer is used.
7. Review & Export provides the MP4, narration, subtitles and a ZIP containing the project assets. There is no YouTube upload in this build.

## API keys

Open **Settings → API Connections**. Keys are stored in the local `.env` file, which is git-ignored. They are not written into Python source code. The account ID is stored as a non-secret `.env` value.

- **DeepSeek**: required for the 10-idea generator.
- **Gemini**: required for idea selection and story writing.
- **Cloudflare Account ID + API Token**: required for FLUX.2 Klein 9B image generation. Workers AI usage is billed according to Cloudflare's current pricing; it is not unlimited free generation.
- **Shotstack**: optional. Use the Stage key with Stage mode for watermarked testing. Production mode uses production credits.

Use each provider's **Test** button before starting a production run. The Shotstack test checks credentials only and does not submit a paid render.

## Character database

The character bible is stored in `output/creative_studio.sqlite3`. In Settings, save a detailed description and the local path to a reference image. The FLUX.2 Klein 9B model supports up to four reference images; this implementation uses the single primary reference image. The reference is resized to fit the model's documented input limit.

## Daily schedule

Set the daily idea time in Settings. The local Studio process must be running at that time. If the computer is off, the scheduler checks again after the Studio is next launched. Generated ideas stay in the local SQLite database until you approve them.

## Run

Use Python 3.10–3.12 as required by the upstream YAAS dependencies:

```bash
pip install -r requirements.txt
python gui.py
```

The app opens at `http://localhost:7070`. API keys are entered in the UI after startup.

## Notes

- The Shotstack cloud renderer requires production or stage API credentials and incurs the provider's applicable usage/credit charges.
- The Cloudflare image generator uses a hosted model; it does not run locally on the computer.
- YouTube OAuth upload is disabled in this build.
- The upstream project license and attribution notices are retained.
