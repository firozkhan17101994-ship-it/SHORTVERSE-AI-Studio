import json
import shutil
import subprocess
import tempfile
import unittest
from html.parser import HTMLParser
from pathlib import Path


FRONTEND = Path("mobile_app/android/app/src/main/assets/index.html")


class InlineScriptExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_script = False
        self.parts = []
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "script":
            self.in_script = True
            self.parts = []

    def handle_data(self, data):
        if self.in_script:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "script" and self.in_script:
            self.scripts.append("".join(self.parts))
            self.in_script = False


@unittest.skipUnless(shutil.which("node"), "Node.js is required for frontend syntax validation")
class FrontendSyntaxTests(unittest.TestCase):
    def test_multitrack_audio_clip_draws_waveform_in_timeline(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn("Audio clip waveform", html)
        self.assertIn("waveformUrl", html)
        self.assertIn("waveContext.fillStyle='#60a5fa'", html)

    def test_timeline_waveform_is_cached_and_uses_trim_range(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn("const waveformPeaksCache=new Map()", html)
        self.assertIn("waveformPeaksCache.get(waveformUrl)", html)
        self.assertIn("waveformPeaksCache.set(waveformUrl,waveformTask)", html)
        self.assertIn("Number(clip.source_in)", html)
        self.assertIn("Number(clip.source_out)", html)

    def test_audio_preview_decodes_and_draws_waveform(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn("Audio waveform preview", html)
        self.assertIn("decodeAudioData(buffer)", html)
        self.assertIn("getChannelData(0)", html)

    def test_timeline_media_preview_has_keyframe_scrubber(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn("Keyframe preview time", html)
        self.assertIn("applyKeyframePreview", html)
        self.assertIn("media.addEventListener('timeupdate'", html)

    def test_keyframe_editor_exposes_start_and_end_property_controls(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn("input.setAttribute('aria-label',label+' '+point)", html)
        self.assertIn("ensureKeyframePair()", html)

    def test_keyframe_editor_creates_distinct_start_and_end_frames(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn("clip.keyframes=[{time:0,x:.5,y:.5,scale:1,opacity:1},{time:endTime,x:.5,y:.5,scale:1,opacity:1}]", html)
        self.assertIn("ensureKeyframePair", html)
        self.assertIn("clip.keyframes.push({...clip.keyframes[0],time:endTime})", html)

    def test_editor_workspace_has_sticky_mobile_navigation(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn("class=\"editorNav\"", html)
        self.assertIn("href=\"#scenesArea\"", html)
        self.assertIn("href=\"#multitrackPanel\"", html)
        self.assertIn("position:sticky;top:0", html)
        self.assertIn("@media(max-width:480px)", html)

    def test_recent_projects_use_cards_and_open_editor_on_selection(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn("row.className='projectCard'", html)
        self.assertIn("className='projectCardInfo'", html)
        self.assertIn("scrollIntoView({behavior:'smooth',block:'start'})", html)

    def test_media_rights_log_can_be_exported_as_txt(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn('id="exportRightsNotes"', html)
        self.assertIn("SHORTVERSE-media-rights-log.txt", html)
        self.assertIn("new Blob([content]", html)

    def test_media_rights_log_saves_source_and_license_notes_locally(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn('id="rightsNotes"', html)
        self.assertIn('id="saveRightsNotes"', html)
        self.assertIn("localStorage.setItem('shortverse_rights_notes'", html)
        self.assertIn("loadRightsNotes()", html)

    def test_homepage_includes_copyright_safety_checklist(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn('id="rightsGuide"', html)
        self.assertIn("licence/permission", html)
        self.assertIn("YouTube Audio Library", html)
        self.assertIn("zero-risk guarantee nahi deti", html)

    def test_premium_homepage_sections_and_responsive_navigation_exist(self):
        html = FRONTEND.read_text(encoding="utf-8")
        for section in ("appHeader", "hero", "toolGrid", "projectLibrary", "storyWorkspace", "referenceWorkspace", "audioWorkspace", "editorWorkspace"):
            self.assertIn(section, html)
        self.assertIn("@media(min-width:720px)", html)
        self.assertIn("href=\"#storyWorkspace\"", html)

    def test_thumbnail_studio_creates_16_9_and_9_16_pngs_from_scene_images(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn('id="thumbnailWorkspace"', html)
        self.assertIn('href="#thumbnailWorkspace"', html)
        self.assertIn('id="thumbnailRatio"', html)
        self.assertIn('id="thumbnailCanvas"', html)
        self.assertIn('id="generateThumbnail"', html)
        self.assertIn("canvas.toBlob", html)
        self.assertIn("/thumbnail", html)
        self.assertIn("SHORTVERSE-thumbnail-", html)
        self.assertIn("scene.status==='needs_image'", html)

    def test_backend_health_check_runs_automatically_on_app_launch(self):
        html = FRONTEND.read_text(encoding="utf-8")
        handler = html.index("$('checkBackend').onclick=async()=>{")
        auto_check = html.index("$('checkBackend').click();", handler)
        self.assertGreater(auto_check, handler)
        self.assertIn('id="backendIndicator"', html)

    def test_health_status_discloses_free_manual_storyboard_fallback(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn("manual_storyboard_fallback", html)
        self.assertIn("Manual image mode:", html)

    def test_storyboard_scene_has_manual_image_upload_control(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn("Use uploaded image for this scene", html)
        self.assertIn("/scenes/'+s.id+'/image", html)
        self.assertIn("image/png,image/jpeg,image/webp", html)
        self.assertIn("sceneImageFile", html)

    def test_android_native_downloads_receive_optional_private_access_key(self):
        source = Path("mobile_app/android/app/src/main/java/com/shortverse/studio/MainActivity.java").read_text(encoding="utf-8")
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn('addJavascriptInterface', source)
        self.assertIn('@JavascriptInterface', source)
        self.assertIn('X-Shortverse-Key', source)
        self.assertIn('window.ShortverseNative.setAccessKey(key)', html)
        self.assertIn("appassets.androidplatform.net", source)

    def test_android_webview_uses_https_asset_loader_for_backend_cors(self):
        html = FRONTEND.read_text(encoding="utf-8")
        source = Path("mobile_app/android/app/src/main/java/com/shortverse/studio/MainActivity.java").read_text(encoding="utf-8")
        gradle = Path("mobile_app/android/app/build.gradle").read_text(encoding="utf-8")
        self.assertIn("WebViewAssetLoader", source)
        self.assertIn("WebViewClientCompat", source)
        self.assertIn("https://appassets.androidplatform.net/assets/index.html", source)
        self.assertIn("androidx.webkit:webkit:1.12.1", gradle)
        gradle_properties = Path("mobile_app/android/gradle.properties").read_text(encoding="utf-8")
        self.assertIn("android.useAndroidX=true", gradle_properties)
        self.assertIn("setAllowFileAccess(false)", source)
        self.assertIn("setBackendUrl(String url)", source)
        self.assertIn("backendHost.equals(uri.getHost())", source)
        self.assertIn("ShortverseNative.setBackendUrl(base())", html)
        self.assertIn("window.ShortverseNative.setBackendUrl(value)", html)
        self.assertIn("function base(){const value=", html)

    def test_android_webview_blocks_file_url_cross_origin_and_mixed_content(self):
        source = Path("mobile_app/android/app/src/main/java/com/shortverse/studio/MainActivity.java").read_text(encoding="utf-8")
        self.assertIn("setAllowFileAccessFromFileURLs(false)", source)
        self.assertIn("setAllowUniversalAccessFromFileURLs(false)", source)
        self.assertIn("WebSettings.MIXED_CONTENT_NEVER_ALLOW", source)
        self.assertIn("setSafeBrowsingEnabled(true)", source)

    def test_android_version_is_incremented_for_current_release(self):
        gradle = Path("mobile_app/android/app/build.gradle").read_text(encoding="utf-8")
        self.assertIn("versionCode 4", gradle)
        self.assertIn("versionName '1.3'", gradle)

    def test_android_manifest_uses_branded_vector_launcher_icon(self):
        manifest = Path("mobile_app/android/app/src/main/AndroidManifest.xml").read_text(encoding="utf-8")
        icon = Path("mobile_app/android/app/src/main/res/drawable/shortverse_icon.xml").read_text(encoding="utf-8")
        self.assertIn('android:icon="@drawable/shortverse_icon"', manifest)
        self.assertIn('android:viewportWidth="48"', icon)
        self.assertIn("#7048F5", icon)
        self.assertIn("#FFFFFF", icon)

    def test_video_and_subtitle_download_links_use_authenticated_download_handler(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn('id="download" download="SHORTVERSE-Short.mp4"', html)
        self.assertIn('id="subtitles" download="SHORTVERSE-subtitles.srt"', html)

    def test_known_backend_url_is_preconfigured_for_first_launch(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn('id="backend" type="url" value="https://shortverse-ai-studio.onrender.com"', html)

    def test_private_backend_access_key_can_be_saved_and_sent_with_api_requests(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn('id="accessKey"', html)
        self.assertIn('id="saveAccessKey"', html)
        self.assertIn("shortverse_access_key", html)
        self.assertIn("X-Shortverse-Key", html)
        self.assertIn("window.fetch=(resource,options={})", html)
        self.assertIn("target.origin===new URL(base()).origin", html)
        self.assertIn("loadProtectedMedia(element,url)", html)
        self.assertIn("downloadProtectedMedia(url,filename)", html)
        self.assertIn("link.dataset.shortversePrepared='true'", html)
        self.assertIn("link.dataset.shortversePrepared==='true'", html)
        self.assertIn("loadProtectedMedia(img,base()+s.image_url", html)
        self.assertIn("loadProtectedMedia(player,url)", html)
        self.assertIn("loadProtectedMedia($('renderPreview')", html)
        self.assertIn("if(window.ShortverseNative)return", html)

    def test_pwa_manifest_has_installable_app_metadata(self):
        assets = FRONTEND.parent
        manifest = json.loads((assets / "manifest.webmanifest").read_text(encoding="utf-8"))
        self.assertEqual(manifest["name"], "SHORTVERSE AI Studio")
        self.assertEqual(manifest["start_url"], "/app/")
        self.assertEqual(manifest["scope"], "/app/")
        self.assertEqual(manifest["display"], "standalone")
        self.assertTrue(manifest["icons"])

    def test_pwa_shell_registration_and_offline_cache_exclude_api(self):
        html = FRONTEND.read_text(encoding="utf-8")
        worker = (FRONTEND.parent / "sw.js").read_text(encoding="utf-8")
        self.assertIn('rel="manifest"', html)
        self.assertIn("navigator.serviceWorker.register('./sw.js'", html)
        self.assertIn("location.pathname.startsWith('/app/')", html)
        self.assertIn('url.pathname.startsWith("/app/")', worker)
        self.assertIn('request.method !== "GET"', worker)
        self.assertIn('const CACHE_NAME = "shortverse-shell-v2"', worker)

    def test_pwa_service_worker_preserves_other_app_caches(self):
        worker = (FRONTEND.parent / "sw.js").read_text(encoding="utf-8")
        self.assertIn("const CACHE_PREFIX", worker)
        self.assertIn("shortverse-shell-", worker)
        self.assertIn("key.startsWith(CACHE_PREFIX) && key !== CACHE_NAME", worker)
        self.assertIn("shortverse-shell-v2", worker)

    def test_pwa_offline_navigation_uses_cached_app_shell(self):
        worker = (FRONTEND.parent / "sw.js").read_text(encoding="utf-8")
        self.assertIn("request.mode", worker)
        self.assertIn("navigate", worker)
        self.assertIn("self.registration.scope", worker)
        self.assertIn("./index.html", worker)
        self.assertIn("status: 503", worker)

    def test_story_draft_autosaves_locally_after_edits(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn('id="draftStatus"', html)
        self.assertIn("function persistStoryDraft(showMessage=false)", html)
        self.assertIn("setTimeout(()=>persistStoryDraft(false),700)", html)
        self.assertIn("localStorage.setItem('shortverse_story_draft'", html)
        self.assertIn("persistStoryDraft(false);say(", html)
        self.assertIn("Saved story draft loaded.", html)
    def test_story_draft_flushes_pending_autosave_on_background(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn("window.addEventListener('pagehide'", html)
        self.assertIn("document.addEventListener('visibilitychange'", html)
        self.assertIn("document.visibilityState==='hidden'", html)
        self.assertIn("persistStoryDraft(false)", html)
    def test_timeline_keeps_local_recovery_copy_until_project_save(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn("function timelineRecoveryKey()", html)
        self.assertIn("shortverse_timeline_recovery_", html)
        self.assertIn("function saveTimelineRecoveryDraft()", html)
        self.assertIn("An unsaved local timeline recovery copy was found.", html)
        self.assertIn("Restore it?", html)
        self.assertIn("clearTimelineRecoveryDraft(savedProjectId)", html)
    def test_timeline_interactions_refresh_local_recovery_snapshot(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn("if(!host.dataset.recoveryBound)", html)
        self.assertIn("['change','pointerup','pointercancel','drop']", html)
        self.assertIn("host.addEventListener(type,()=>saveTimelineRecoveryDraft())", html)

    def test_export_preferences_load_and_save_locally(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn("loadExportPreferences();", html)
        self.assertIn("addEventListener('change',saveExportPreferences)", html)
        self.assertIn("shortverse_export_preferences", html)

    def test_multitrack_export_uses_selected_quality(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn("quality:$('exportQuality').value||'720p'", html)
        self.assertIn("id=\"exportQuality\"", html)

    def test_ai_video_generator_exposes_text_and_image_to_video_controls(self):
        html = FRONTEND.read_text(encoding="utf-8")
        for element_id in ("aiVideoPrompt", "aiVideoModel", "aiVideoRatio", "aiVideoImage",
                           "aiVideoDuration", "startImageToVideo", "startAiVideo",
                           "aiVideoPreview", "aiVideoDownload"):
            self.assertIn(f'id="{element_id}"', html)
        self.assertIn("/api/video/generate-from-image", html)
        self.assertIn("/api/video/generate", html)

    def test_ai_video_controls_follow_live_model_capabilities(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn("function syncVideoControls()", html)
        self.assertIn("o.dataset.startFrame", html)
        self.assertIn("o.dataset.allowedDurations", html)
        self.assertIn("o.dataset.minDuration", html)
        self.assertIn("o.dataset.maxDuration", html)
        self.assertIn("o.dataset.aspectRatios", html)
        self.assertIn("durationChoices", html)
        self.assertIn("ratioChoices", html)

    def test_ai_video_ratio_choices_match_supported_shortverse_outputs(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn("filter(v=>['9:16','16:9'].includes(v))", html)
        self.assertIn("if(!ratio.options.length)", html)
        self.assertIn("Selected free model 9:16 ya 16:9 output support nahi karta", html)

    def test_ai_video_jobs_use_access_key_polling_and_protected_mp4_preview(self):
        html = FRONTEND.read_text(encoding="utf-8")
        self.assertIn("headers:headers(),body:form", html)
        self.assertIn("headers:{...headers(),'Content-Type':'application/json'}", html)
        self.assertIn("Date.now()+15*60*1000", html)
        self.assertIn("/api/video/jobs/'+d.job_id", html)
        self.assertIn("loadProtectedMedia($('aiVideoPreview'),url)", html)
        self.assertIn("downloadProtectedMedia(url,'SHORTVERSE-AI-Video.mp4')", html)

    def test_inline_javascript_parses(self):
        html = FRONTEND.read_text(encoding="utf-8")
        parser = InlineScriptExtractor()
        parser.feed(html)
        self.assertTrue(parser.scripts, "No inline script found in frontend HTML")
        for index, script in enumerate(parser.scripts, start=1):
            with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8") as handle:
                handle.write(script)
                handle.flush()
                result = subprocess.run(
                    ["node", "--check", handle.name],
                    capture_output=True,
                    text=True,
                    check=False,
                )
            self.assertEqual(
                result.returncode,
                0,
                f"Inline script {index} has a JavaScript syntax error:\n{result.stderr}",
            )


if __name__ == "__main__":
    unittest.main()
