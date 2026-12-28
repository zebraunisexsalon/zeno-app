package com.zebra.zeno

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.graphics.drawable.Icon
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.IBinder
import android.os.Looper
import android.os.PowerManager
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.telecom.TelecomManager
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import com.k2fsa.sherpa.onnx.FeatureConfig
import com.k2fsa.sherpa.onnx.GeneratedAudio
import com.k2fsa.sherpa.onnx.KeywordSpotter
import com.k2fsa.sherpa.onnx.KeywordSpotterConfig
import com.k2fsa.sherpa.onnx.OfflineTts
import com.k2fsa.sherpa.onnx.OfflineTtsConfig
import com.k2fsa.sherpa.onnx.OfflineTtsModelConfig
import com.k2fsa.sherpa.onnx.OfflineTtsVitsModelConfig
import com.k2fsa.sherpa.onnx.OnlineModelConfig
import com.k2fsa.sherpa.onnx.OnlineTransducerModelConfig
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.text.Normalizer

fun prefs(c: Context) = c.getSharedPreferences("zeno", Context.MODE_PRIVATE)

/* आवाज़ और "हाय ज़ेनो": ऐप और पीछे वाला हिस्सा दोनों इसी को इस्तेमाल करते हैं */
object Shared {
    @Volatile var front = false
    @Volatile var onSwitch: (() -> Unit)? = null
    private var tts: OfflineTts? = null
    private var kws: KeywordSpotter? = null

    private fun copyAsset(c: Context, path: String, out: File) {
        val children = c.assets.list(path) ?: emptyArray()
        if (children.isEmpty()) {
            out.parentFile?.mkdirs()
            c.assets.open(path).use { i -> out.outputStream().use { o -> i.copyTo(o) } }
        } else {
            out.mkdirs()
            for (child in children) copyAsset(c, path + "/" + child, File(out, child))
        }
    }

    @Synchronized fun voice(c: Context): OfflineTts? {
        if (tts != null) return tts
        try {
            val dir = File(c.filesDir, "voice")
            val done = File(c.filesDir, "voice.ok")
            if (!done.exists()) {
                copyAsset(c, "voice", dir)
                done.createNewFile()
            }
            val d = dir.absolutePath
            val vits = OfflineTtsVitsModelConfig(model = d + "/model.onnx", tokens = d + "/tokens.txt", dataDir = d + "/espeak-ng-data")
            tts = OfflineTts(config = OfflineTtsConfig(model = OfflineTtsModelConfig(vits = vits, numThreads = 2)))
        } catch (e: Throwable) {
            tts = null
        }
        return tts
    }

    @Synchronized fun spotter(c: Context): KeywordSpotter? {
        if (kws != null) return kws
        val p = prefs(c)
        val key = "wakeFail" + c.packageManager.getPackageInfo(c.packageName, 0).versionName
        val fails = p.getInt(key, 0)
        if (fails >= 2) return null
        p.edit().putInt(key, fails + 1).commit()
        try {
            val transducer = OnlineTransducerModelConfig(encoder = "wake/encoder.onnx", decoder = "wake/decoder.onnx", joiner = "wake/joiner.onnx")
            val config = KeywordSpotterConfig(
                featConfig = FeatureConfig(sampleRate = 16000, featureDim = 80),
                modelConfig = OnlineModelConfig(transducer = transducer, tokens = "wake/tokens.txt", numThreads = 1),
                maxActivePaths = 8, keywordsFile = "wake/keywords.txt",
                keywordsScore = 3.0f, keywordsThreshold = 0.05f, numTrailingBlanks = 1)
            kws = KeywordSpotter(assetManager = c.applicationContext.assets, config = config)
            p.edit().putInt(key, 0).commit()
        } catch (e: Throwable) {
            kws = null
        }
        return kws
    }
}

fun openMic(): AudioRecord? {
    return try {
        val min = AudioRecord.getMinBufferSize(16000, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        val rec = AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, 16000, AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT, maxOf(min, 16000))
        if (rec.state != AudioRecord.STATE_INITIALIZED) { rec.release(); return null }
        rec.startRecording()
        rec
    } catch (e: Exception) {
        null
    }
}

/* दूर की धीमी आवाज़ को ज़्यादा से ज़्यादा 8 गुना तक तेज़ करना */
private var loud = 0f

fun boost(buf: ShortArray, n: Int): FloatArray {
    var peak = 0f
    for (i in 0 until n) peak = maxOf(peak, Math.abs(buf[i] / 32768.0f))
    loud = maxOf(peak, loud * 0.95f)
    val gain = (0.5f / maxOf(loud, 0.001f)).coerceIn(1f, 8f)
    return FloatArray(n) { (buf[it] / 32768.0f * gain).coerceIn(-1f, 1f) }
}

fun play(audio: GeneratedAudio, stop: () -> Boolean) {
    val n = audio.samples.size
    if (n == 0) return
    val track = AudioTrack.Builder()
        .setAudioAttributes(AudioAttributes.Builder()
            .setUsage(AudioAttributes.USAGE_MEDIA)
            .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build())
        .setAudioFormat(AudioFormat.Builder()
            .setEncoding(AudioFormat.ENCODING_PCM_FLOAT)
            .setSampleRate(audio.sampleRate)
            .setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build())
        .setBufferSizeInBytes(n * 4)
        .setTransferMode(AudioTrack.MODE_STATIC)
        .build()
    track.write(audio.samples, 0, n, AudioTrack.WRITE_BLOCKING)
    track.play()
    val end = System.currentTimeMillis() + n * 1000L / audio.sampleRate + 1500
    while (!stop() && track.playbackHeadPosition < n && System.currentTimeMillis() < end) Thread.sleep(20)
    track.release()
}

/* कॉल हमेशा स्पीकर पर */
fun placeCall(c: Context, number: String): Boolean {
    return try {
        val extras = Bundle()
        extras.putBoolean(TelecomManager.EXTRA_START_CALL_WITH_SPEAKERPHONE, true)
        (c.getSystemService(Context.TELECOM_SERVICE) as TelecomManager).placeCall(Uri.parse(number), extras)
        true
    } catch (e: Exception) {
        false
    }
}

private const val PAGE = "https://zebraunisexsalon.github.io"
/* पीछे वाला पन्ना: ऐप वाले सारे हुक्म यही समझता है */
private const val OUT_SHIM = """
window.ZenoCall=true;
window.ZenoOut=true;
window.SpeechSynthesisUtterance=function(t){this.text=t};
Object.defineProperty(window,'speechSynthesis',{configurable:true,value:{
getVoices:function(){return []},speak:function(){},cancel:function(){}}});
"""

class ZenoService : Service() {
    private val main = Handler(Looper.getMainLooper())
    @Volatile private var alive = true
    @Volatile private var busy = false
    @Volatile private var busySince = 0L
    @Volatile private var quietUntil = 0L
    private var started = false
    private var recognizer: SpeechRecognizer? = null
    private var lock: PowerManager.WakeLock? = null
    @Volatile private var talking = false
    private var web: WebView? = null
    private var pageReady = false
    private var question: String? = null
    private var waiting = false
    private val late = Runnable {
        if (waiting) {
            waiting = false
            question = null
            closePage()
            say("माफ़ कीजिए रोशन जी, जवाब नहीं मिला। ज़ेनो खोलकर जाँच लीजिए।")
        }
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (intent?.action == "close") {
            prefs(this).edit().putBoolean("bg", false).apply()
            Shared.onSwitch?.invoke()
            stopSelf()
            return START_NOT_STICKY
        }
        if (!started) {
            try {
                show()
            } catch (e: Exception) {
                stopSelf()
                return START_NOT_STICKY
            }
            started = true
            lock = (getSystemService(Context.POWER_SERVICE) as PowerManager)
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "zeno:wake").apply { acquire() }
            Thread { loop() }.start()
            page()
        }
        /* सूचना का "बोलो" बटन: नाम पुकारे बिना सीधे सुनना */
        if (intent?.action == "talk" && !busy) {
            busy = true
            busySince = System.currentTimeMillis()
            say("जी, बोलिए रोशन जी।", listenNext = true)
        }
        return START_NOT_STICKY
    }

    private fun show(info: String = "\"हाय ज़ेनो\" बोलकर पूछिए") {
        val manager = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager
        manager.createNotificationChannel(NotificationChannel("zeno", "Zeno", NotificationManager.IMPORTANCE_LOW))
        val open = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        val close = PendingIntent.getService(this, 1, Intent(this, ZenoService::class.java).setAction("close"), PendingIntent.FLAG_IMMUTABLE)
        val talk = PendingIntent.getService(this, 2, Intent(this, ZenoService::class.java).setAction("talk"), PendingIntent.FLAG_IMMUTABLE)
        val none: Icon? = null
        val note = Notification.Builder(this, "zeno")
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setContentTitle("Zeno बाहर सुन रहा है")
            .setContentText(info)
            .setStyle(Notification.BigTextStyle().bigText(info))
            .setOnlyAlertOnce(true)
            .setContentIntent(open)
            .addAction(Notification.Action.Builder(none, "🎤 बोलो", talk).build())
            .addAction(Notification.Action.Builder(none, "Close", close).build())
            .setOngoing(true)
            .build()
        if (Build.VERSION.SDK_INT >= 30) startForeground(7, note, ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE)
        else startForeground(7, note)
    }

    private fun loop() {
        try {
            val spotter = Shared.spotter(this) ?: run { main.post { stopSelf() }; return }
            val buf = ShortArray(1600)
            var rec: AudioRecord? = null
            val stream = spotter.createStream("")
            val audioManager = getSystemService(Context.AUDIO_SERVICE) as AudioManager
            val clock = java.text.SimpleDateFormat("h:mm", java.util.Locale.US)
            var level = 0
            var heard = 0
            var told = 0L
            var mic = "शुरू हो रहा"
            while (alive) {
                val now = System.currentTimeMillis()
                /* जाँच की लाइन: माइक, आवाज़ का ज़ोर (0-100), कितनी बार नाम सुना */
                if (now - told > 3000) {
                    told = now
                    val line = "माइक: " + mic + " • आवाज़: " + level + " • \"हाय ज़ेनो\" सुना: " + heard + " बार • " + clock.format(java.util.Date(now))
                    main.post { if (alive) try { show(line) } catch (e: Exception) {} }
                    level = 0
                }
                if (busy && ((!talking && now - busySince > 20000) || Shared.front)) {
                    busy = false
                    main.post { recognizer?.destroy(); recognizer = null }
                }
                /* ऐप खुला हो या फ़ोन पर बात चल रही हो तो यह नहीं सुनता */
                val wanted = !Shared.front && !busy && now > quietUntil && audioManager.mode == AudioManager.MODE_NORMAL
                if (!wanted) {
                    rec?.let { it.release(); rec = null; spotter.reset(stream) }
                    Thread.sleep(200)
                    continue
                }
                val r = rec ?: openMic().also { rec = it }
                if (r == null) { mic = "बंद (नहीं मिला)"; Thread.sleep(1000); continue }
                val n = r.read(buf, 0, buf.size)
                if (n <= 0) { mic = "बंद (पढ़ नहीं पाया)"; r.release(); rec = null; Thread.sleep(500); continue }
                mic = "चालू"
                for (i in 0 until n) level = maxOf(level, Math.abs(buf[i].toInt()) * 100 / 32768)
                stream.acceptWaveform(boost(buf, n), 16000)
                var found = false
                while (!found && spotter.isReady(stream)) {
                    spotter.decode(stream)
                    found = spotter.getResult(stream).keyword.isNotEmpty()
                }
                if (found) {
                    r.release(); rec = null
                    spotter.reset(stream)
                    heard++
                    told = 0L
                    busy = true
                    busySince = System.currentTimeMillis()
                    main.post { say("जी, बोलिए रोशन जी।", listenNext = true) }
                }
            }
            rec?.release()
            stream.release()
        } catch (e: Throwable) {
            main.post { stopSelf() }
        }
    }

    private fun done() {
        quietUntil = System.currentTimeMillis() + 1500
        busy = false
    }

    /* "जी, बोलिए" के बाद भी 15 सेकंड तक सुनते रहना */
    private fun hear(again: Boolean = false, until: Long = System.currentTimeMillis() + if (again) 6000 else 15000) {
        if (!alive || Shared.front || !SpeechRecognizer.isRecognitionAvailable(this)) { done(); return }
        recognizer?.destroy()
        val r = SpeechRecognizer.createSpeechRecognizer(this)
        recognizer = r
        r.setRecognitionListener(object : RecognitionListener {
            override fun onResults(results: Bundle) {
                handle(results.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION) ?: arrayListOf())
            }
            override fun onError(error: Int) {
                if (alive && !Shared.front && System.currentTimeMillis() < until && (error == SpeechRecognizer.ERROR_NO_MATCH ||
                        error == SpeechRecognizer.ERROR_SPEECH_TIMEOUT)) {
                    busySince = System.currentTimeMillis()
                    main.postDelayed({ if (alive && busy) hear(again, until) }, 150)
                    return
                }
                if (again) say("माफ़ कीजिए रोशन जी, सुनाई नहीं दिया।")
                else say("रोशन जी, एक बार फिर बोलिए।", listenNext = true, retry = true)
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

    /* नुक़्ता और निशान हटाकर, ताकि नाम ठीक से मिले */
    private fun norm(t: String) = " " + Normalizer.normalize(t.lowercase(), Normalizer.Form.NFD)
        .replace("\u093c", "").replace(Regex("[?,।!.\\s]+"), " ").trim() + " "

    private fun handle(heard: List<String>) {
        val isCall = Regex(" (कॉल|काल|call) | फोन (लगा|लगाओ|करो|कर दो|मिलाओ) ")
        val contacts = try { JSONArray(prefs(this).getString("contacts", "[]")) } catch (e: Exception) { JSONArray() }
        var asked = false
        for (text in heard) {
            val t = norm(text)
            if (!isCall.containsMatchIn(t)) continue
            asked = true
            val found = (0 until contacts.length()).map { contacts.getJSONArray(it) }.filter { c ->
                val names = c.getJSONArray(2)
                (0 until names.length()).any { t.contains(norm(names.getString(it))) }
            }
            if (found.size > 1) { say("रोशन जी, एक बार में एक ही नाम बोलिए।"); return }
            if (found.size == 1) {
                val number = "tel:+91" + found[0].getString(0)
                val name = found[0].getString(1)
                say("जी रोशन जी, " + name + " को कॉल लगा रहा हूँ।") {
                    if (checkSelfPermission(Manifest.permission.CALL_PHONE) != PackageManager.PERMISSION_GRANTED || !placeCall(this, number))
                        say("माफ़ कीजिए रोशन जी, कॉल नहीं लग पाई।")
                }
                return
            }
        }
        if (asked) say("माफ़ कीजिए रोशन जी, नाम समझ नहीं आया।") else askPage(heard)
    }

    private fun closePage() {
        web?.destroy()
        web = null
        pageReady = false
    }

    private fun page(): WebView? {
        web?.let { return it }
        return try {
            if (!WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER) ||
                !WebViewFeature.isFeatureSupported(WebViewFeature.DOCUMENT_START_SCRIPT)) return null
            val w = WebView(this)
            w.settings.javaScriptEnabled = true
            w.settings.domStorageEnabled = true
            w.webViewClient = object : WebViewClient() {
                override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                    val u = request.url.toString()
                    if (u.startsWith("tel:")) {
                        if (request.isForMainFrame && Regex("tel:\\+91[0-9]{10}").matches(u)) placeCall(this@ZenoService, u)
                        return true
                    }
                    return !u.startsWith(PAGE + "/")
                }

                override fun onPageFinished(view: WebView, url: String) {
                    if (web !== view) return
                    pageReady = true
                    send()
                }

                override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
                    if (request.isForMainFrame) main.post { if (web === view) closePage() }
                }
            }
            WebViewCompat.addWebMessageListener(w, "ZenoNative", setOf(PAGE)) { _, message, _, isMainFrame, _ ->
                val m = message.data
                if (isMainFrame && m != null && m.startsWith("R") && waiting) reply(m.substring(1))
            }
            WebViewCompat.addDocumentStartJavaScript(w, OUT_SHIM, setOf(PAGE))
            w.loadUrl(PAGE + "/zeno.html")
            web = w
            w
        } catch (e: Exception) {
            null
        }
    }

    private fun askPage(heard: List<String>) {
        if (heard.isEmpty()) { say("माफ़ कीजिए रोशन जी, सुनाई नहीं दिया।"); return }
        if (page() == null) { say("माफ़ कीजिए रोशन जी, ज़ेनो ऐप खोलकर पूछिए।"); return }
        question = JSONArray(heard).toString()
        waiting = true
        busy = true
        busySince = System.currentTimeMillis()
        main.removeCallbacks(late)
        main.postDelayed(late, 17000)
        if (pageReady) send()
    }

    private fun send() {
        val q = question ?: return
        question = null
        web?.evaluateJavascript("window.__zask&&__zask(" + q + ")", null)
    }

    private fun reply(data: String) {
        waiting = false
        main.removeCallbacks(late)
        try {
            val r = JSONObject(data)
            say(r.getString("t"), listenNext = r.optBoolean("more"))
        } catch (e: Exception) {
            done()
        }
    }

    private fun say(text: String, listenNext: Boolean = false, retry: Boolean = false, after: () -> Unit = {}) {
        busy = true
        busySince = System.currentTimeMillis()
        talking = true
        Thread {
            try {
                Shared.voice(this)?.generate(text, speed = 1.1f)?.let { audio -> play(audio) { !alive } }
            } catch (e: Throwable) {
            }
            main.post {
                talking = false
                if (listenNext && alive) { busySince = System.currentTimeMillis(); hear(retry) }
                else { done(); if (alive) after() }
            }
        }.start()
    }

    override fun onDestroy() {
        alive = false
        main.removeCallbacks(late)
        closePage()
        recognizer?.destroy()
        recognizer = null
        try { lock?.release() } catch (e: Exception) {}
        super.onDestroy()
    }
}
