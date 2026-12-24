# SHORTVERSE AI Studio

A mobile-first, self-hostable story and short-video production studio. The repository contains a FastAPI backend, a browser/PWA studio, and an Android WebView app.

## Current capabilities

- Create storyboards from scripts (4–8 scenes) and choose 9:16 or 16:9.
- Edit scene text and visual prompts; manage project character notes and structured character profiles.
- Upload reference images and voice samples (upload support does not mean reference-conditioned image generation or voice cloning is available).
- Upload your own PNG/JPG/WEBP image for any storyboard scene (up to 10 MB) as a no-provider/manual visual workflow.
- Create and save custom 16:9 YouTube thumbnails or 9:16 Shorts covers from a selected scene, with editable Hindi/Urdu/Hinglish headline text.
- Build and edit a multitrack timeline with video, image, audio and text clips, trims, fades, visibility/mute controls and keyframe effects.
- Export timeline MP4 with FFmpeg in 720p or 1080p, preserving the selected portrait or landscape aspect ratio.
- Generate/download subtitle files and project backup archives.
- Recover story drafts and timeline metadata locally in the browser.
- Use the installable PWA shell at `/app/` when served over HTTPS by a compatible deployment.

## Requirements

- Python 3.11+
- FFmpeg and FFprobe available on PATH for MP4 timeline rendering
- Android build: Java 17, Android SDK platform 35 and build tools 35.0.0

Install Python dependencies:

```bash
python -m pip install -r requirements.txt
```

Run the backend from the repository root:

```bash
uvicorn auto_producer_api:app --host 0.0.0.0 --port 8000
```

Then open `http://localhost:8000/` for the API root or `http://localhost:8000/app/` for the studio shell. The interactive API documentation is available at `/docs`.

## Configuration and free-tier notes

- `OUTPUT_DIR` optionally changes where generated project files are stored; the default is `/tmp/shortverse`.
- `SHORTVERSE_ACCESS_KEY` optionally protects project APIs. Set a long random secret in the backend host, then enter the same key in the studio's **Private access key** field. `/health` and the PWA shell remain public for connection checks and app loading; project APIs require the key. The key is stored in the browser's local storage on that device.
- `POLLINATIONS_API_KEY` enables provider-based AI scene images. Without it, storyboards still generate in free manual mode with clearly labelled placeholders; upload your own PNG/JPG/WEBP image for each scene before rendering. AI image regeneration remains unavailable until a provider key is configured.
- The AI Video Studio exposes text-to-video and image-to-video endpoints, loads the provider's `free=true` model catalogue, and checks each model's advertised duration, aspect ratio and start-frame capability before submission. A configured `POLLINATIONS_API_KEY` is required; provider quotas, account balance/credits, model availability and free-tier limits may still affect generation. A key in the environment is not proof that a live MP4 generation will succeed.
- `POLLINATIONS_IMAGE_MODEL` optionally selects the configured image model; the current default is `flux`.
- Text-to-speech uses the gTTS package and depends on network access to its provider.
- No paid API is required by the local code path documented here. Provider availability, quotas, and terms can change; configure only services you have permission to use.

## Android APK build

The GitHub Actions workflow `.github/workflows/android-apk.yml` runs backend regression tests and builds a debug APK on relevant pushes to `main`, or manually via workflow dispatch.

To build locally:

```bash
cd mobile_app/android
gradle assembleDebug
```

The debug APK is written to `app/build/outputs/apk/debug/app-debug.apk`. GitHub Actions uploads the APK as the `SHORTVERSE-AI-Studio-debug-APK` artifact (14-day retention). This is a debug build, not a Play Store release.

## Verification

Run backend and frontend regression tests:

```bash
python -m unittest discover -s tests -v
```

The test suite includes FFmpeg integration coverage for audio mixing/fades, video layers, text overlays, muted/hidden tracks, and MP4 validation. CI also compiles the Android debug APK.

## Known limitations

- The current health endpoint reports `voice_cloning_api: false` and `reference_conditioned_images: false`. Voice-sample and character-reference uploads do not activate those capabilities. The `ai_video_api` health flag indicates that a provider key is configured; it does not perform a live generation test.
- Provider-based AI image generation requires a configured key and is not guaranteed to be available on a free tier; the manual storyboard/image-upload workflow works without a paid API.
- Browser-local draft and timeline recovery data are stored on that device/browser. They are not a substitute for saving the project to the backend, and media files themselves are not embedded in the local recovery snapshot.
- A successful CI APK build does not prove installation or runtime behavior on every physical Android device. PWA installation and live-host deployment should be tested on the target host/device.
- Production deployment should configure HTTPS, persistent project storage, access controls and appropriate request/file limits before exposing user projects publicly.

## Project links

- Live backend previously configured for this project: https://shortverse-ai-studio.onrender.com/
- Repository: https://github.com/firozkhan17101994-ship-it/SHORTVERSE-AI-Studio
