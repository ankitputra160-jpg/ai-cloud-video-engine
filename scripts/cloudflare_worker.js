/**
 * scripts/cloudflare_worker.js — 24x7 Instant Telegram Webhook + Smart AI Brain (Cloudflare Worker)
 * Zero hardcoded secrets. Configure all tokens in Cloudflare Dashboard -> Settings -> Variables and Secrets:
 *   Required: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_IDS, GH_PAT
 *   Recommended (Security): WEBHOOK_SECRET
 *   LLM Chat Brain (auto failover): GROQ_API_KEYS -> OPENAI_API_KEYS -> APINEX_API_KEYS -> GH_PAT (GitHub Models)
 *   Optional: GH_REPO (default: ankitputra160-jpg/ai-cloud-video-engine)
 */

const DEFAULT_REPO = "ankitputra160-jpg/ai-cloud-video-engine";
const WORKFLOW_FILE = "generate_documentary.yml";

const VALID_STYLES = new Set([
  "Auto",
  "Documentary",
  "2D Animation",
  "Vox Explainer",
  "Historical",
  "Scientific",
  "Biographical",
]);

const VALID_SUB_STYLES = new Set([
  "auto",
  "karaoke_word_highlight",
  "cinematic_clean_box",
  "bold_impact_pop",
  "yellow_documentary_classic",
  "minimal_lower_third",
]);

const INTENT_SYSTEM_PROMPT = `You are the intelligent AI Video Assistant for @aivideoenginebot (Hindi/Hinglish/English).
Analyze the user's message and classify intent strictly as JSON:
{
  "intent": "make_video | make_short | auto_trending | status | queue | cancel | chat",
  "topic": "<clean concise video topic or empty>",
  "language": "hi | en",
  "duration": 90,
  "style": "Auto | Documentary | 2D Animation | Vox Explainer | Historical | Scientific | Biographical",
  "subtitle_style": "auto | karaoke_word_highlight | cinematic_clean_box | bold_impact_pop | yellow_documentary_classic | minimal_lower_third",
  "voice_engine": "auto | voicestudio | omnivoice | fish | sarvam | edge",
  "run_id": "",
  "reply": "<helpful friendly Hindi/Hinglish answer when intent is chat, or short confirmation>"
}
Rules:
- Default language='hi' unless user asks for English.
- Use make_short (default duration 45) if user mentions shorts, reels, 9:16, vertical, or <=60s.
- Use make_video (default duration 90) for documentary/long videos.
- Use auto_trending when user says auto/trending/khud topic dhundo.
- Use chat when user only greets, asks questions, or brainstorms (do NOT trigger video).
Return strict JSON only.`;

function parseKeys(raw) {
  return String(raw || "")
    .split(/[,;\s\n]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

function stripThinkAndFences(raw) {
  return String(raw || "")
    .replace(/<think>[\s\S]*?<\/think>/gi, "")
    .replace(/^```(?:json)?\s*/i, "")
    .replace(/\s*```$/i, "")
    .trim();
}

function extractJson(raw) {
  const cleaned = stripThinkAndFences(raw);
  try {
    return JSON.parse(cleaned);
  } catch {
    const m = cleaned.match(/\{[\s\S]*\}/);
    if (m) {
      try {
        return JSON.parse(m[0]);
      } catch {
        return null;
      }
    }
    return null;
  }
}

async function sendTelegram(token, chatId, text) {
  if (!token || !chatId) return;
  await fetch(`https://api.telegram.org/bot${token}/sendMessage`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      chat_id: String(chatId),
      text: String(text).slice(0, 4000),
      disable_web_page_preview: true,
    }),
  });
}

async function ghRequest(ghToken, path, method = "GET", body = null) {
  if (!ghToken) return { status: 0, data: null };
  const opts = {
    method,
    headers: {
      Authorization: `Bearer ${ghToken}`,
      Accept: "application/vnd.github+json",
      "X-GitHub-Api-Version": "2022-11-28",
      "User-Agent": "ai-cloud-video-engine-cf-worker",
    },
  };
  if (body !== null) {
    opts.headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const resp = await fetch(`https://api.github.com${path}`, opts);
  const txt = await resp.text();
  let data = null;
  try {
    data = txt ? JSON.parse(txt) : null;
  } catch {
    data = null;
  }
  return { status: resp.status, data };
}

async function triggerWorkflow(repo, ghToken, inputs) {
  const res = await ghRequest(
    ghToken,
    `/repos/${repo}/actions/workflows/${WORKFLOW_FILE}/dispatches`,
    "POST",
    { ref: "main", inputs }
  );
  if (res.status >= 200 && res.status < 300) {
    return { ok: true, info: `https://github.com/${repo}/actions/workflows/${WORKFLOW_FILE}` };
  }
  return { ok: false, info: `GitHub HTTP ${res.status}` };
}

async function listRuns(repo, ghToken, perPage = 8) {
  const res = await ghRequest(
    ghToken,
    `/repos/${repo}/actions/workflows/${WORKFLOW_FILE}/runs?per_page=${perPage}`
  );
  return res.status === 200 && res.data?.workflow_runs ? res.data.workflow_runs : [];
}

async function callOpenAICompatible(endpoint, keys, models, prompt) {
  for (const key of keys) {
    for (const model of models) {
      try {
        const resp = await fetch(`${endpoint}/chat/completions`, {
          method: "POST",
          headers: {
            Authorization: `Bearer ${key}`,
            "Content-Type": "application/json",
          },
          body: JSON.stringify({
            model,
            messages: [
              { role: "system", content: INTENT_SYSTEM_PROMPT },
              { role: "user", content: prompt },
            ],
            temperature: 0.3,
            max_tokens: 450,
            response_format: { type: "json_object" },
          }),
        });
        if (!resp.ok) continue;
        const data = await resp.json();
        const content = data?.choices?.[0]?.message?.content;
        const parsed = extractJson(content);
        if (parsed && parsed.intent) return parsed;
      } catch {
        // Rotate to next key/model cleanly
      }
    }
  }
  return null;
}

async function runSmartBrain(userText, env) {
  // Fast 0.3s Groq -> OpenAI -> ApiNex -> Free GitHub Models failover chain
  const groqKeys = parseKeys(env.GROQ_API_KEYS || env.GROQ_API_KEY);
  if (groqKeys.length) {
    const r = await callOpenAICompatible(
      "https://api.groq.com/openai/v1",
      groqKeys,
      ["qwen/qwen3.8-27b", "openai/gpt-oss-120b", "openai/gpt-oss-20b", "llama-3.3-70b-versatile"],
      userText
    );
    if (r) return r;
  }

  const openaiKeys = parseKeys(env.OPENAI_API_KEYS || env.OPENAI_API_KEY);
  if (openaiKeys.length) {
    const r = await callOpenAICompatible(
      "https://api.openai.com/v1",
      openaiKeys,
      ["gpt-4o-mini"],
      userText
    );
    if (r) return r;
  }

  const apinexKeys = parseKeys(env.APINEX_API_KEYS || env.APINEX_API_KEY);
  if (apinexKeys.length) {
    const r = await callOpenAICompatible(
      "https://apinex.bond/v1",
      apinexKeys,
      ["free/gemini-3.8-flash", "free/claude-sonnet-4.6", "deepseek-v4-flash", "gpt-4o-mini"],
      userText
    );
    if (r) return r;
  }

  const ghKeys = parseKeys(env.GH_MODELS_TOKEN || env.GH_PAT);
  if (ghKeys.length) {
    const r = await callOpenAICompatible(
      "https://models.inference.ai.azure.com",
      ghKeys,
      ["gpt-4o-mini", "Mistral-Large-2411"],
      userText
    );
    if (r) return r;
  }

  return null;
}

function parseSlashFlags(rawArg) {
  let lang = "hi";
  let dur = "";
  let txt = String(rawArg || "").trim();
  if (txt.includes("--en")) {
    lang = "en";
    txt = txt.replace(/--en/g, "").trim();
  } else if (txt.includes("--hi")) {
    lang = "hi";
    txt = txt.replace(/--hi/g, "").trim();
  }
  const mDur = txt.match(/--duration\s+(\d+)/);
  if (mDur) {
    dur = mDur[1];
    txt = txt.replace(/--duration\s+\d+/, "").trim();
  }
  return { topic: txt, lang, dur };
}

async function handleSlashCommand(text, chatId, env, repo, ghToken, botToken) {
  const [rawCmd, ...rest] = text.trim().split(/\s+/);
  const cmd = rawCmd.split("@")[0].toLowerCase();
  const arg = rest.join(" ").trim();

  if (cmd === "/start" || cmd === "/help") {
    await sendTelegram(
      botToken,
      chatId,
      "🤖 AI Cloud Video Engine — 24x7 Smart Remote\n\n" +
        "अब आप सीधा हिंदी/Hinglish में भी लिख सकते हैं, जैसे:\n" +
        '"AI स्कैम पर 45 सेकंड का शॉर्ट वीडियो बना दो"\n\n' +
        "या सीधे कमांड्स:\n" +
        "• /make <topic> — 1080p Long Video\n" +
        "• /short <topic> — 9:16 Vertical Shorts\n" +
        "• /auto — Auto Trending Video\n" +
        "• /status — Workflow व LLM स्टेटस\n" +
        "• /queue — Pending/Running Jobs\n" +
        "• /cancel [run_id] — Job रोकें"
    );
    return;
  }

  if (cmd === "/make" || cmd === "/short" || cmd === "/auto") {
    const isShort = cmd === "/short";
    const isAuto = cmd === "/auto";
    const { topic, lang, dur } = parseSlashFlags(arg);
    if (!isAuto && !topic) {
      await sendTelegram(botToken, chatId, `⚠️ टॉपिक लिखें, जैसे:\n${cmd} भारत में UPI सुरक्षा का सच`);
      return;
    }
    const inputs = {
      topic: isAuto ? "auto" : topic.slice(0, 140),
      language: lang,
      duration: dur || (isShort ? "45" : isAuto ? "60" : "90"),
      resolution: isShort ? "shorts" : "1080p",
      style: isShort ? "Vox Explainer" : "Auto",
      subtitle_style: isShort ? "karaoke_word_highlight" : "auto",
      voice_engine: "auto",
      llm_mode: "auto",
    };
    const res = await triggerWorkflow(repo, ghToken, inputs);
    const msg = res.ok
      ? `${isShort ? "📱 9:16 Shorts" : isAuto ? "🔥 Auto-Trending Video" : "🎬 1080p Video"} Triggered!\nTopic: ${inputs.topic}\n⏱️ ${inputs.duration}s | 🌐 ${lang}\n🔗 ${res.info}`
      : `❌ Dispatch failed: ${res.info}`;
    await sendTelegram(botToken, chatId, msg);
    return;
  }

  if (cmd === "/status") {
    const runs = await listRuns(repo, ghToken, 3);
    const latest = runs[0];
    const runLine = latest
      ? `Latest Run #${latest.run_number} (${latest.status} / ${latest.conclusion || "active"})\n${latest.html_url || ""}`
      : "कोई हालिया GitHub run नहीं मिला।";
    const groqN = parseKeys(env.GROQ_API_KEYS || env.GROQ_API_KEY).length;
    const oaN = parseKeys(env.OPENAI_API_KEYS || env.OPENAI_API_KEY).length;
    const apxN = parseKeys(env.APINEX_API_KEYS || env.APINEX_API_KEY).length;
    await sendTelegram(
      botToken,
      chatId,
      `📊 24x7 Cloud Worker Status\n\n${runLine}\n\n🔑 Worker LLM Pool:\nGroq: ${groqN} | OpenAI: ${oaN} | ApiNex: ${apxN}`
    );
    return;
  }

  if (cmd === "/queue") {
    const runs = await listRuns(repo, ghToken, 10);
    const pending = runs.filter((r) => ["queued", "in_progress", "waiting"].includes(r.status));
    if (!pending.length) {
      await sendTelegram(botToken, chatId, "✅ Queue खाली है — कोई pending job नहीं चल रही।");
    } else {
      const list = pending.map((r) => `• Run #${r.run_number} (ID: ${r.id}) [${r.status}]`).join("\n");
      await sendTelegram(botToken, chatId, `⏳ Active / Queued Jobs:\n${list}`);
    }
    return;
  }

  if (cmd === "/cancel") {
    const cancelled = [];
    if (arg && /^\d+$/.test(arg)) {
      const r = await ghRequest(ghToken, `/repos/${repo}/actions/runs/${arg}/cancel`, "POST");
      if (r.status === 200 || r.status === 202) cancelled.push(arg);
    } else {
      const runs = await listRuns(repo, ghToken, 10);
      for (const run of runs) {
        if (["queued", "in_progress", "waiting"].includes(run.status)) {
          const r = await ghRequest(ghToken, `/repos/${repo}/actions/runs/${run.id}/cancel`, "POST");
          if (r.status === 200 || r.status === 202) cancelled.push(run.id);
        }
      }
    }
    await sendTelegram(
      botToken,
      chatId,
      cancelled.length ? `🛑 Cancelled Runs: ${cancelled.join(", ")}` : "ℹ️ Cancel करने के लिए कोई active run नहीं।"
    );
    return true;
  }
  return false;
}

async function processUpdate(update, env) {
  const msg = update?.message;
  const chatId = String(msg?.chat?.id || "");
  const text = String(msg?.text || "").trim();
  if (!chatId || !text) return;

  const allowed = new Set(parseKeys(env.TELEGRAM_CHAT_IDS));
  if (!allowed.has(chatId)) return;

  const botToken = String(env.TELEGRAM_BOT_TOKEN || "").trim();
  const ghToken = String(env.GH_PAT || "").trim();
  const repo = String(env.GH_REPO || DEFAULT_REPO).trim();
  if (!botToken) return;

  if (text.startsWith("/")) {
    const handled = await handleSlashCommand(text, chatId, env, repo, ghToken, botToken);
    if (handled !== false) return;
  }

  const parsed = await runSmartBrain(text.replace(/^\/+/, "").trim(), env);
  if (!parsed) {
    await sendTelegram(botToken, chatId, "🤖 AI Brain अभी व्यस्त है — सीधा `/make <topic>` या `/short <topic>` भेजें।");
    return;
  }

  const intent = String(parsed.intent || "chat").toLowerCase();
  if (intent === "status") return handleSlashCommand("/status", chatId, env, repo, ghToken, botToken);
  if (intent === "queue") return handleSlashCommand("/queue", chatId, env, repo, ghToken, botToken);
  if (intent === "cancel") {
    return handleSlashCommand(`/cancel ${parsed.run_id || ""}`.trim(), chatId, env, repo, ghToken, botToken);
  }

  const lang = String(parsed.language || "hi").toLowerCase() === "en" ? "en" : "hi";
  const durInt = Math.max(10, Math.min(1500, parseInt(parsed.duration, 10) || (intent === "make_short" ? 45 : 90)));
  const style = VALID_STYLES.has(parsed.style) ? parsed.style : intent === "make_short" ? "Vox Explainer" : "Auto";
  const subStyle = VALID_SUB_STYLES.has(parsed.subtitle_style)
    ? parsed.subtitle_style
    : intent === "make_short"
    ? "karaoke_word_highlight"
    : "auto";

  if (intent === "auto_trending") {
    const res = await triggerWorkflow(repo, ghToken, {
      topic: "auto",
      language: lang,
      duration: String(durInt),
      resolution: durInt <= 60 ? "shorts" : "1080p",
      style,
      subtitle_style: subStyle,
      voice_engine: "auto",
      llm_mode: "auto",
    });
    await sendTelegram(
      botToken,
      chatId,
      res.ok
        ? `🔥 AI Brain: Auto-Trending Video शुरू!\n⏱️ ${durInt}s | 🌐 ${lang} | 📝 ${subStyle}\n🔗 ${res.info}`
        : `❌ Auto dispatch failed: ${res.info}`
    );
    return;
  }

  const topic = String(parsed.topic || "").trim();
  if ((intent === "make_video" || intent === "make_short") && topic) {
    const isShort = intent === "make_short";
    const res = await triggerWorkflow(repo, ghToken, {
      topic: topic.slice(0, 140),
      language: lang,
      duration: String(durInt),
      resolution: isShort ? "shorts" : "1080p",
      style,
      subtitle_style: subStyle,
      voice_engine: "auto",
      llm_mode: "auto",
    });
    await sendTelegram(
      botToken,
      chatId,
      res.ok
        ? `🧠 AI ने आपका निर्देश समझा — ${isShort ? "📱 9:16 Shorts" : "🎬 1080p Video"} शुरू!\n📌 Topic: ${topic}\n⏱️ ${durInt}s | 🌐 ${lang} | 🎨 ${style} | 📝 ${subStyle}\n🔗 ${res.info}`
        : `❌ Dispatch failed: ${res.info}`
    );
    return;
  }

  await sendTelegram(botToken, chatId, parsed.reply || "जी बताएं, किस टॉपिक पर वीडियो बनाना है?");
}

export default {
  async fetch(request, env, ctx) {
    if (request.method === "GET") {
      return new Response(JSON.stringify({ status: "ok", bot: "ai-cloud-video-engine-worker" }), {
        headers: { "Content-Type": "application/json" },
      });
    }
    if (request.method !== "POST") {
      return new Response("Method Not Allowed", { status: 405 });
    }

    if (env.WEBHOOK_SECRET) {
      const hdr = request.headers.get("X-Telegram-Bot-Api-Secret-Token") || "";
      if (hdr !== env.WEBHOOK_SECRET) {
        return new Response("Forbidden", { status: 403 });
      }
    }

    let update = null;
    try {
      update = await request.json();
    } catch {
      return new Response("Bad Request", { status: 400 });
    }

    ctx.waitUntil(processUpdate(update, env));
    return new Response("ok", { status: 200 });
  },
};
