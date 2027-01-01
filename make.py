import os, shutil, subprocess, urllib.request, tarfile

def w(p, s):
    os.makedirs(os.path.dirname(p) or '.', exist_ok=True)
    open(p, 'w', encoding='utf-8').write(s.lstrip())

w('settings.gradle', r'''
pluginManagement { repositories { google(); mavenCentral(); gradlePluginPortal() } }
dependencyResolutionManagement { repositories { google(); mavenCentral() } }
rootProject.name = 'zeno'
include ':app'
''')
w('build.gradle', r'''
plugins {
  id 'com.android.application' version '8.5.2' apply false
  id 'org.jetbrains.kotlin.android' version '2.0.21' apply false
}
''')
w('gradle.properties', 'android.useAndroidX=true\norg.gradle.jvmargs=-Xmx3g\n')
w('app/build.gradle', r'''
plugins {
  id 'com.android.application'
  id 'org.jetbrains.kotlin.android'
}
android {
  namespace 'com.zebra.zeno'
  compileSdk 34
  defaultConfig {
    applicationId 'com.zebra.zeno'
    minSdk 26
    targetSdk 34
    versionCode((System.getenv('GITHUB_RUN_NUMBER') ?: '1') as int)
    versionName(System.getenv('GITHUB_RUN_NUMBER') ?: '1')
    ndk { abiFilters 'arm64-v8a', 'armeabi-v7a' }
  }
  signingConfigs {
    zeno {
      storeFile file('../zeno.keystore')
      storePassword 'zenozeno'
      keyAlias 'zeno'
      keyPassword 'zenozeno'
    }
  }
  buildTypes { release { signingConfig signingConfigs.zeno; minifyEnabled false } }
  compileOptions { sourceCompatibility JavaVersion.VERSION_17; targetCompatibility JavaVersion.VERSION_17 }
  kotlinOptions { jvmTarget = '17' }
  androidResources { noCompress 'onnx' }
}
dependencies {
  implementation files('libs/sherpa-onnx.aar')
  implementation 'androidx.webkit:webkit:1.11.0'
  implementation 'androidx.core:core:1.13.1'
}
''')
w('app/src/main/AndroidManifest.xml', r'''
<manifest xmlns:android="http://schemas.android.com/apk/res/android">
  <uses-permission android:name="android.permission.INTERNET"/>
  <uses-permission android:name="android.permission.RECORD_AUDIO"/>
  <uses-permission android:name="android.permission.CALL_PHONE"/>
  <uses-permission android:name="android.permission.FOREGROUND_SERVICE"/>
  <uses-permission android:name="android.permission.FOREGROUND_SERVICE_MICROPHONE"/>
  <uses-permission android:name="android.permission.POST_NOTIFICATIONS"/>
  <uses-permission android:name="android.permission.WAKE_LOCK"/>
  <uses-feature android:name="android.hardware.telephony" android:required="false"/>
  <queries><intent><action android:name="android.speech.RecognitionService"/></intent></queries>
  <application android:label="Zeno" android:icon="@drawable/icon" android:theme="@style/Z" android:allowBackup="false">
    <activity android:name=".MainActivity" android:exported="true" android:launchMode="singleTask"
        android:configChanges="orientation|screenSize|keyboardHidden" android:windowSoftInputMode="adjustResize">
      <intent-filter>
        <action android:name="android.intent.action.MAIN"/>
        <category android:name="android.intent.category.LAUNCHER"/>
      </intent-filter>
    </activity>
    <provider android:name="androidx.core.content.FileProvider" android:authorities="com.zebra.zeno.files" android:exported="false" android:grantUriPermissions="true">
      <meta-data android:name="android.support.FILE_PROVIDER_PATHS" android:resource="@xml/paths"/>
    </provider>
    <service android:name=".ZenoService" android:exported="false" android:foregroundServiceType="microphone"/>
  </application>
</manifest>
''')
base = '''
    <item name="android:windowBackground">@color/bg</item>
    <item name="android:statusBarColor">@color/bg</item>
    <item name="android:navigationBarColor">@color/bg</item>
'''
w('app/src/main/res/xml/paths.xml', '<paths><cache-path name="cam" path="cam/"/></paths>\n')
w('app/src/main/res/values/colors.xml', '<resources><color name="bg">#0E0D12</color></resources>\n')
w('app/src/main/res/values/styles.xml', '<resources><style name="Z" parent="@android:style/Theme.Material.NoActionBar">' + base + '</style></resources>\n')
w('app/src/main/res/values-v31/styles.xml', '<resources><style name="Z" parent="@android:style/Theme.Material.NoActionBar">' + base + '<item name="android:windowSplashScreenBackground">@color/bg</item><item name="android:windowSplashScreenAnimatedIcon">@android:color/transparent</item></style></resources>\n')

w('app/src/main/java/com/zebra/zeno/MainActivity.kt', r'''
package com.zebra.zeno

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.view.WindowManager
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.AudioTrack
import android.os.Bundle
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Toast
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import org.json.JSONArray
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicInteger

private const val SITE = "https://zebraunisexsalon.github.io"
private const val SHIM = """
(function(){
var n=window.ZenoNative;
window.ZenoCall=true;
window.ZenoBg=true;
window.SpeechSynthesisUtterance=function(t){this.text=t};
Object.defineProperty(window,'speechSynthesis',{configurable:true,value:{
getVoices:function(){return []},
speak:function(u){n.postMessage('S'+u.text)},
cancel:function(){n.postMessage('C')}}});
function R(){}
R.prototype.start=function(){
var r=this;
window.__zr={
result:function(a){if(r.onresult)r.onresult({results:[a.map(function(t){return {transcript:t}})]})},
error:function(e){if(r.onerror)r.onerror({error:e})},
end:function(){if(r.onend)r.onend()}};
n.postMessage('L')};
window.SpeechRecognition=R;
window.webkitSpeechRecognition=R;
})();
"""

class MainActivity : Activity() {
    private lateinit var web: WebView
    private var recognizer: SpeechRecognizer? = null
    private val voiceThread = Executors.newSingleThreadExecutor()
    private val turn = AtomicInteger()

    @Volatile private var resumed = false
    @Volatile private var alive = true
    @Volatile private var micHeld = false
    @Volatile private var quietUntil = 0L
    private val speaking = AtomicInteger()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        web = WebView(this)
        web.setBackgroundColor(0xFF0E0D12.toInt())
        web.settings.javaScriptEnabled = true
        web.settings.domStorageEnabled = true
        web.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val u = request.url.toString()
                if (u.startsWith("tel:")) {
                    if (request.isForMainFrame && Regex("tel:\\+91[0-9]{10}").matches(u)) call(u)
                    return true
                }
                return !u.startsWith(SITE + "/")
            }

            override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
                if (request.isForMainFrame) {
                    val page = "<body style='background:#0e0d12;color:#fff;text-align:center;font-size:24px;padding-top:120px'>" +
                        "<p>इंटरनेट नहीं है</p><a style='color:#ff9ccb' href='" + SITE + "/zeno.html'>दोबारा खोलो</a></body>"
                    view.loadDataWithBaseURL(null, page, "text/html", "utf-8", null)
                }
            }
        }
        web.webChromeClient = object : WebChromeClient() {
            override fun onShowFileChooser(view: WebView, callback: ValueCallback<Array<Uri>>, params: WebChromeClient.FileChooserParams): Boolean {
                picker?.onReceiveValue(null)
                picker = callback
                if (params.isCaptureEnabled && openCamera()) return true
                val i = Intent(Intent.ACTION_GET_CONTENT).addCategory(Intent.CATEGORY_OPENABLE).setType("image/*")
                if (params.mode == WebChromeClient.FileChooserParams.MODE_OPEN_MULTIPLE) i.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
                return try {
                    startActivityForResult(i, 4)
                    true
                } catch (e: Exception) {
                    picker = null
                    false
                }
            }
        }
        setContentView(web)
        if (WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER) &&
            WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)) {
            WebViewCompat.addWebMessageListener(web, "ZenoNative", setOf(SITE)) { _, message, _, isMainFrame, _ ->
                val m = message.data
                if (isMainFrame && m != null && m.isNotEmpty()) {
                    when (m[0]) {
                        'S' -> speak(m.substring(1))
                        'C' -> turn.incrementAndGet()
                        'L' -> listen()
                        'A' -> listenAgain(0)
                        'Q' -> pushSwitch()
                        'B' -> setOutside(m == "B1")
                        'P' -> prefs(this).edit().putString("contacts", m.substring(1)).apply()
                    }
                }
            }
            WebViewCompat.addDocumentStartJavaScript(web, SHIM, setOf(SITE))
        } else {
            Toast.makeText(this, "Play Store में Android System WebView अपडेट कीजिए", Toast.LENGTH_LONG).show()
        }
        web.loadUrl(SITE + "/zeno.html")
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        Shared.onSwitch = { runOnUiThread { pushSwitch() } }
        voiceThread.execute { if (Shared.voice(this) == null) runOnUiThread { Toast.makeText(this, "आवाज़ लोड नहीं हुई", Toast.LENGTH_LONG).show() } }
        Thread { wakeLoop() }.start()
        if (!micAllowed()) requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), 1)
    }

    private var wanted: String? = null
    private var picker: ValueCallback<Array<Uri>>? = null
    private var shot: Uri? = null

    /* सीधा कैमरा: फ़ोटो ऐप के अंदर की अस्थायी जगह में बनती है, गैलरी में नहीं जाती */
    private fun openCamera(): Boolean {
        return try {
            val dir = java.io.File(cacheDir, "cam")
            dir.mkdirs()
            dir.listFiles()?.forEach { if (System.currentTimeMillis() - it.lastModified() > 600000) it.delete() }
            val u = androidx.core.content.FileProvider.getUriForFile(this, "com.zebra.zeno.files", java.io.File(dir, "p" + System.currentTimeMillis() + ".jpg"))
            val i = Intent(android.provider.MediaStore.ACTION_IMAGE_CAPTURE)
                .putExtra(android.provider.MediaStore.EXTRA_OUTPUT, u)
                .addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION or Intent.FLAG_GRANT_READ_URI_PERMISSION)
            i.clipData = android.content.ClipData.newRawUri("photo", u)
            shot = u
            startActivityForResult(i, 5)
            true
        } catch (e: Exception) {
            shot = null
            false
        }
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == 5) {
            val u = shot
            picker?.onReceiveValue(if (resultCode == RESULT_OK && u != null) arrayOf(u) else null)
            picker = null
            shot = null
            return
        }
        if (requestCode != 4) return
        val clip = data?.clipData
        val uris: Array<Uri>? = if (resultCode != RESULT_OK) null
            else if (clip != null) Array(clip.itemCount) { clip.getItemAt(it).uri }
            else data?.data?.let { arrayOf(it) }
        picker?.onReceiveValue(uris)
        picker = null
    }

    private fun call(number: String) {
        if (checkSelfPermission(Manifest.permission.CALL_PHONE) != PackageManager.PERMISSION_GRANTED) {
            wanted = number
            requestPermissions(arrayOf(Manifest.permission.CALL_PHONE), 2)
            return
        }
        if (!placeCall(this, number)) Toast.makeText(this, "कॉल नहीं लग पाई", Toast.LENGTH_LONG).show()
    }

    private fun dialer(number: String) {
        try {
            startActivity(Intent(Intent.ACTION_DIAL, Uri.parse(number)))
        } catch (e: Exception) {
            Toast.makeText(this, "कॉल नहीं लग पाई", Toast.LENGTH_LONG).show()
        }
    }

    private fun pushSwitch() = js("window.__zbg&&__zbg(" + prefs(this).getBoolean("bg", false) + ")")

    private fun setOutside(on: Boolean) {
        if (!on) {
            prefs(this).edit().putBoolean("bg", false).apply()
            stopService(Intent(this, ZenoService::class.java))
            pushSwitch()
            return
        }
        val need = mutableListOf(Manifest.permission.RECORD_AUDIO, Manifest.permission.CALL_PHONE)
        if (Build.VERSION.SDK_INT >= 33) need.add(Manifest.permission.POST_NOTIFICATIONS)
        val missing = need.filter { checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }
        if (missing.isEmpty()) enableOutside() else requestPermissions(missing.toTypedArray(), 3)
    }

    private fun enableOutside() {
        prefs(this).edit().putBoolean("bg", true).apply()
        startOutside()
        pushSwitch()
    }

    private fun startOutside() {
        try {
            startForegroundService(Intent(this, ZenoService::class.java))
        } catch (e: Exception) {
            Toast.makeText(this, "बाहर सुनना चालू नहीं हुआ", Toast.LENGTH_LONG).show()
        }
    }

    override fun onRequestPermissionsResult(requestCode: Int, permissions: Array<out String>, grantResults: IntArray) {
        if (requestCode == 3) {
            if (micAllowed() && checkSelfPermission(Manifest.permission.CALL_PHONE) == PackageManager.PERMISSION_GRANTED) enableOutside()
            else Toast.makeText(this, "माइक और फ़ोन की इजाज़त चाहिए", Toast.LENGTH_LONG).show()
            return
        }
        val number = wanted
        if (requestCode != 2 || number == null) return
        wanted = null
        val ok = grantResults.isNotEmpty() && grantResults[0] == PackageManager.PERMISSION_GRANTED
        if (ok) call(number) else dialer(number)
    }

    private fun micAllowed() = checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED

    private fun js(code: String) = runOnUiThread { web.evaluateJavascript(code, null) }

    private fun speak(text: String) {
        val mine = turn.incrementAndGet()
        speaking.incrementAndGet()
        voiceThread.execute {
            try {
                for (part in text.split(Regex("(?<=[।?!])"))) {
                    if (mine != turn.get()) break
                    if (part.isBlank()) continue
                    val audio = Shared.voice(this)?.generate(part, speed = 1.1f) ?: break
                    if (mine == turn.get()) play(audio) { mine != turn.get() }
                }
            } catch (e: Throwable) {
                runOnUiThread { Toast.makeText(this, "आवाज़ नहीं चली", Toast.LENGTH_SHORT).show() }
            } finally {
                quietUntil = maxOf(quietUntil, System.currentTimeMillis() + 700)
                speaking.decrementAndGet()
            }
        }
    }

    /* सवाल बोलने के बाद अपने आप "हाँ / नहीं" सुनना */
    private fun listenAgain(tries: Int) {
        if (!resumed) return
        if (speaking.get() > 0 && tries < 200) web.postDelayed({ listenAgain(tries + 1) }, 150)
        else js("(function(){var y=document.getElementById('yn'),g=document.getElementById('g');if(y&&g&&!y.hidden)g.click()})()")
    }

    private fun fail(code: String) {
        quietUntil = System.currentTimeMillis() + 500
        js("window.__zr&&(__zr.error('" + code + "'),__zr.end())")
    }

    /* गोला दबाने के बाद 15 सेकंड तक सुनते रहना */
    private fun listen(until: Long = System.currentTimeMillis() + 15000) {
        val mine = turn.incrementAndGet()
        if (!micAllowed()) {
            requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), 1)
            fail("not-allowed")
            return
        }
        if (!SpeechRecognizer.isRecognitionAvailable(this)) {
            fail("no-speech")
            Toast.makeText(this, "फ़ोन में Google ऐप चालू कीजिए", Toast.LENGTH_LONG).show()
            return
        }
        quietUntil = System.currentTimeMillis() + 20000
        if (micHeld) {
            web.postDelayed({ if (resumed && turn.get() == mine) listen(until) }, 150)
            return
        }
        recognizer?.destroy()
        val r = SpeechRecognizer.createSpeechRecognizer(this)
        recognizer = r
        r.setRecognitionListener(object : RecognitionListener {
            private fun again(code: String) {
                if (code == "no-speech" && resumed && turn.get() == mine && System.currentTimeMillis() < until)
                    web.postDelayed({ if (resumed && turn.get() == mine) listen(until) }, 150)
                else fail(code)
            }

            override fun onResults(results: Bundle) {
                quietUntil = System.currentTimeMillis() + 500
                val list = results.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                if (list.isNullOrEmpty()) again("no-speech")
                else js("window.__zr&&(__zr.result(" + JSONArray(list).toString() + "),__zr.end())")
            }

            override fun onError(error: Int) {
                again(when (error) {
                    SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS -> "not-allowed"
                    SpeechRecognizer.ERROR_NETWORK, SpeechRecognizer.ERROR_NETWORK_TIMEOUT -> "network"
                    else -> "no-speech"
                })
            }

            override fun onReadyForSpeech(params: Bundle?) {}
            override fun onBeginningOfSpeech() {}
            override fun onRmsChanged(rmsdB: Float) {}
            override fun onBufferReceived(buffer: ByteArray?) {}
            override fun onEndOfSpeech() {}
            override fun onPartialResults(partialResults: Bundle?) {}
            override fun onEvent(eventType: Int, params: Bundle?) {}
        })
        r.startListening(Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
            .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            .putExtra(RecognizerIntent.EXTRA_LANGUAGE, "hi-IN")
            .putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 5))
    }

    private fun wakeLoop() {
        try {
            val spotter = Shared.spotter(this) ?: return
            val buf = ShortArray(1600)
            var rec: AudioRecord? = null
            var stream = spotter.createStream("")
            while (alive) {
                val wanted = resumed && micAllowed() && speaking.get() == 0 && System.currentTimeMillis() > quietUntil
                if (!wanted) {
                    rec?.let { it.release(); rec = null; micHeld = false; spotter.reset(stream) }
                    Thread.sleep(100)
                    continue
                }
                val r = rec ?: openMic().also { rec = it; micHeld = it != null }
                if (r == null) { Thread.sleep(1000); continue }
                val n = r.read(buf, 0, buf.size)
                if (n <= 0) { r.release(); rec = null; micHeld = false; Thread.sleep(500); continue }
                stream.acceptWaveform(boost(buf, n), 16000)
                var found = false
                while (!found && spotter.isReady(stream)) {
                    spotter.decode(stream)
                    found = spotter.getResult(stream).keyword.isNotEmpty()
                }
                if (found) {
                    r.release(); rec = null; micHeld = false
                    spotter.reset(stream)
                    quietUntil = System.currentTimeMillis() + 5000
                    runOnUiThread { wake() }
                }
            }
            rec?.release()
            stream.release()
        } catch (e: Throwable) {
            micHeld = false
        }
    }

    /* "हाय ज़ेनो" सुनते ही: पहले "जी, बोलिए", फिर सुनना। "आवाज़ बंद" हो तो सीधे सुनना */
    private fun wake() {
        val tap = "(function(){var g=document.getElementById('g'),m=document.getElementById('main');if(g&&m&&!m.hidden)g.click()})()"
        web.evaluateJavascript("(function(){var m=document.getElementById('main');return !m||m.hidden?'off':localStorage.getItem('zmute')==='1'?'mute':'talk'})()") { state ->
            if (state.contains("mute")) js(tap)
            else if (state.contains("talk")) {
                val mine = turn.incrementAndGet()
                speaking.incrementAndGet()
                voiceThread.execute {
                    try {
                        Shared.voice(this)?.generate("जी, बोलिए रोशन जी।", speed = 1.1f)?.let { audio -> play(audio) { mine != turn.get() } }
                    } catch (e: Throwable) {
                    } finally {
                        speaking.decrementAndGet()
                        if (mine == turn.get()) js(tap)
                    }
                }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        resumed = true
        Shared.front = true
        quietUntil = 0L
        if (prefs(this).getBoolean("bg", false) && micAllowed()) startOutside()
        pushSwitch()
    }

    override fun onDestroy() {
        alive = false
        Shared.onSwitch = null
        super.onDestroy()
    }

    override fun onPause() {
        resumed = false
        Shared.front = false
        turn.incrementAndGet()
        recognizer?.destroy()
        recognizer = null
        js("window.__zr&&__zr.end()")
        super.onPause()
    }
}
''')

w('app/src/main/java/com/zebra/zeno/ZenoService.kt', open('ZenoService.kt', encoding='utf-8').read())

def get(url, path):
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    urllib.request.urlretrieve(url, path)

R = 'https://github.com/k2-fsa/sherpa-onnx/releases/download/'
get(R + 'v1.12.23/sherpa-onnx-1.12.23.aar', 'app/libs/sherpa-onnx.aar')
get(R + 'tts-models/vits-piper-hi_IN-pratham-medium.tar.bz2', 'dl/voice.tar.bz2')
tarfile.open('dl/voice.tar.bz2').extractall('dl', filter='data')
src = 'dl/vits-piper-hi_IN-pratham-medium'
dst = 'app/src/main/assets/voice'
os.makedirs(dst, exist_ok=True)
shutil.copy(src + '/hi_IN-pratham-medium.onnx', dst + '/model.onnx')
shutil.copy(src + '/tokens.txt', dst + '/tokens.txt')
shutil.copytree(src + '/espeak-ng-data', dst + '/espeak-ng-data', dirs_exist_ok=True)
K = 'sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01'
get(R + 'kws-models/' + K + '.tar.bz2', 'dl/wake.tar.bz2')
tarfile.open('dl/wake.tar.bz2').extractall('dl', filter='data')
wake = 'app/src/main/assets/wake'
os.makedirs(wake, exist_ok=True)
P = 'epoch-12-avg-2-chunk-16-left-64'
shutil.copy(f'dl/{K}/encoder-{P}.int8.onnx', wake + '/encoder.onnx')
shutil.copy(f'dl/{K}/decoder-{P}.onnx', wake + '/decoder.onnx')
shutil.copy(f'dl/{K}/joiner-{P}.int8.onnx', wake + '/joiner.onnx')
shutil.copy(f'dl/{K}/tokens.txt', wake + '/tokens.txt')
w(wake + '/keywords.txt', '''
▁HE Y ▁ Z EN O @ZENO
▁HA I ▁ Z EN O @ZENO
▁HI ▁ Z EN O @ZENO
▁HA Y ▁ Z EN O @ZENO
▁HIGH ▁ Z EN O @ZENO
▁HE Y ▁ Z IN O @ZENO
▁HI ▁JE N O @ZENO
▁HE Y ▁JE N O @ZENO
▁HIGH ▁ Z IN O @ZENO
▁HI ▁ Z E EN O @ZENO
▁HI ▁ Z AN O @ZENO
▁HI ▁S IN O @ZENO
▁HA Y ▁SE N O @ZENO
▁HI ▁ Z EN N OW @ZENO
▁HA ▁ Z EN O @ZENO
▁HE ▁ Z IN O @ZENO
▁HI ▁DE N O @ZENO
▁HI ▁ Z EN ▁OH @ZENO
▁HA ▁JE N N O @ZENO
▁HI ▁G EN O @ZENO
▁HA Y ▁G IN O @ZENO
▁HE ▁ Z E E ▁NO @ZENO
▁ Z EN O @ZENO
▁ Z IN O @ZENO
▁JE N O @ZENO
▁ Z E E ▁NO @ZENO
''')
get('https://zebraunisexsalon.github.io/zeno-512.png', 'app/src/main/res/drawable-nodpi/icon.png')

if not os.path.exists('zeno.keystore'):
    subprocess.run(['keytool', '-genkeypair', '-keystore', 'zeno.keystore', '-storepass', 'zenozeno', '-keypass', 'zenozeno', '-alias', 'zeno', '-keyalg', 'RSA', '-keysize', '2048', '-validity', '10000', '-dname', 'CN=Zeno'], check=True)
