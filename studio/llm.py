"""Unified LLM client supporting Gemini, OpenAI, Anthropic, and rich bilingual (EN + HI) Mock stories."""

from __future__ import annotations

import json
import os
import re
import ssl
import time
import urllib.error
import urllib.request
from typing import Any

import certifi

from studio.config import StudioConfig, TasteProfile


def _extract_json(text: str) -> dict[str, Any]:
    cleaned = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def _post_json(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: int = 120) -> dict[str, Any]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    ssl_context = ssl.create_default_context(cafile=certifi.where())
    safe_url = re.sub(r"([?&]key=)[^&]+", r"\1[REDACTED]", url)
    retryable_statuses = {429, 500, 502, 503, 504}
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=ssl_context) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            if exc.code in retryable_statuses and attempt < 3:
                time.sleep(2 ** (attempt + 1))
                continue
            raise RuntimeError(f"LLM API HTTP {exc.code} from {safe_url}: {body[:400]}") from exc


class LLMClient:
    def __init__(self, cfg: StudioConfig):
        self.cfg = cfg
        self.provider = str(cfg.story.get("provider", "mock")).lower()
        self.model = str(cfg.story.get("model", "")).strip()
        self.temperature = float(cfg.story.get("temperature", 0.85))

    def generate_json(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        if self.provider == "gemini":
            return self._call_gemini(system_prompt, user_prompt)
        if self.provider == "openai":
            return self._call_openai(system_prompt, user_prompt)
        if self.provider == "anthropic":
            return self._call_anthropic(system_prompt, user_prompt)
        raise ValueError(f"Unsupported live LLM provider: {self.provider!r}")

    def _call_gemini(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        api_key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not set in .env or Settings.")
        model = self.model or "gemini-3.5-flash-lite"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        payload = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {"temperature": self.temperature, "responseMimeType": "application/json"},
        }
        resp = _post_json(url, payload, {"Content-Type": "application/json"})
        return _extract_json(resp["candidates"][0]["content"]["parts"][0]["text"])

    def _call_openai(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        api_key = os.environ.get("OPENAI_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is not set in .env or Settings.")
        model = self.model or "gpt-4.1-mini"
        payload = {
            "model": model,
            "temperature": self.temperature,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        resp = _post_json(
            "https://api.openai.com/v1/chat/completions",
            payload,
            {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        )
        return _extract_json(resp["choices"][0]["message"]["content"])

    def _call_anthropic(self, system_prompt: str, user_prompt: str) -> dict[str, Any]:
        api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set in .env or Settings.")
        model = self.model or "claude-sonnet-4-20250514"
        payload = {
            "model": model,
            "max_tokens": 4096,
            "temperature": self.temperature,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        resp = _post_json(
            "https://api.anthropic.com/v1/messages",
            payload,
            {
                "Content-Type": "application/json",
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            },
        )
        return _extract_json(resp["content"][0]["text"])


# --- Rich offline English & Hindi Mock Story Generators ---

_MOCK_EN: dict[str, list[dict[str, Any]]] = {
    "scifi_noir": [
        {
            "title": "The Glass Memory Exchange",
            "logline": "When an archivist discovers a stolen memory stamped with tomorrow's date, she must trace its owner through a rain-drenched orbital city before midnight erases them both.",
            "setting": "Veridia Ring, a neon-mist orbital station where citizens barter bottled hours.",
            "characters": [
                {"name": "Mira Solis", "role": "Memory Archivist", "trait": "Quietly relentless with a photographic ear for lies"},
                {"name": "Kael Vane", "role": "Former Courier", "trait": "Carries a brass compass pointing toward deleted vaults"},
                {"name": "Archon Hale", "role": "Exchange Director", "trait": "Impeccably calm and hiding a missing decade"},
            ],
        },
        {
            "title": "Static Beneath Europa",
            "logline": "A deep-ice radio technician intercepts a lullaby broadcast from a dome abandoned twenty years ago—and the voice knows her name.",
            "setting": "Station Borealis, suspended beneath three miles of translucent blue ice.",
            "characters": [
                {"name": "Nadia Mercer", "role": "Acoustic Engineer", "trait": "Hears faint frequencies nobody else notices"},
                {"name": "Tomas Sato", "role": "Submersible Pilot", "trait": "Dry humor masking fierce loyalty"},
                {"name": "Dr. Evelyn Rook", "role": "Missing Oceanographer", "trait": "Brilliant theorist whose logs stop mid-sentence"},
            ],
        },
    ],
    "cozy_mystery": [
        {
            "title": "The Bookshop of Borrowed Keys",
            "logline": "Every Tuesday a brass key slips through the mail slot of a misty seaside bookshop—until one unlocks a room that shouldn't exist above the harbor.",
            "setting": "Saltmere-on-Sea, a cobblestone town smelling of cedar smoke, tea, and ocean rain.",
            "characters": [
                {"name": "Clara Finch", "role": "Bookshop Owner", "trait": "Catalogs mysteries by margin notes and tea stains"},
                {"name": "Inspector Owen Pike", "role": "Retired Constable", "trait": "Solves clues best while fixing crooked hinges"},
                {"name": "Beatrice Lark", "role": "Harbor Postmaster", "trait": "Remembers every postcard sent since 1988"},
            ],
        },
    ],
    "mythic_fantasy": [
        {
            "title": "The Cartographer of Sleeping Rivers",
            "logline": "An apprentice mapmaker draws a vanished river back into the world—awakening an ancient lantern spirit bound to guard the last bridge before solstice.",
            "setting": "The Valley of Copper Bells, where mountain mist hides half-forgotten shrines.",
            "characters": [
                {"name": "Arin Vale", "role": "Apprentice Cartographer", "trait": "Draws honest lines even when kings demand straight borders"},
                {"name": "Sera of the Reed", "role": "River Lantern Keeper", "trait": "Speaks in riddles until someone truly listens"},
                {"name": "Elder Corin", "role": "Bridge Mason", "trait": "Reads every stone's age by tapping his knuckle against it"},
            ],
        },
    ],
    "psych_thriller": [
        {
            "title": "Tape Seven at Cedar House",
            "logline": "Inheriting her estranged uncle's cliffside observatory, an audio restorer finds seven cassette tapes—and the seventh describes tonight's storm word for word.",
            "setting": "Cedar House, perched above crashing grey surf with tall shuttered windows.",
            "characters": [
                {"name": "Elena Ward", "role": "Audio Restorer", "trait": "Trusts waveforms over rumors"},
                {"name": "Marcus Cole", "role": "Caretaker", "trait": "Always one step ahead of the hallway lights"},
                {"name": "Dr. Priya Nair", "role": "Sleep Researcher", "trait": "Left annotations written in trembling ink"},
            ],
        },
    ],
    "historical_adventure": [
        {
            "title": "The Lighthouse Keeper's Cipher",
            "logline": "In 1923, a telegraph clerk decodes a rhythmic lantern signal from a forgotten island—launching a race for a lost star chart before the monsoon closes the strait.",
            "setting": "Port Saffron and the wind-lashed Lantern Archipelago.",
            "characters": [
                {"name": "Devika Rao", "role": "Telegraph Clerk", "trait": "Reads Morse rhythms faster than spoken English"},
                {"name": "Captain Jonah Reed", "role": "Mail-Boat Skipper", "trait": "Trusts tides over proclamations"},
                {"name": "Professor Matteo Conti", "role": "Celestial Historian", "trait": "Carries a compass from Venice"},
            ],
        },
    ],
    "warm_slice_of_life": [
        {
            "title": "The Rooftop Radio at 2 AM",
            "logline": "A sound engineer revives his grandfather's tiny rooftop transmitter—and for seven nights, anonymous callers leave messages that gently stitch a neighborhood back together.",
            "setting": "A glowing terrace overlooking rain-washed balconies, jasmine vines, and distant trains.",
            "characters": [
                {"name": "Rohan Kapoor", "role": "Sound Designer", "trait": "Repairs old tube radios and quiet silences"},
                {"name": "Meera Sen", "role": "Night-Shift Florist", "trait": "Leaves marigold notes for tired strangers"},
                {"name": "Mr. Banerjee", "role": "Retired Station Master", "trait": "Treats every call like a departing train"},
            ],
        },
    ],
}

_MOCK_HI: dict[str, list[dict[str, Any]]] = {
    "scifi_noir": [
        {
            "title": "कांच की यादों का बाज़ार",
            "logline": "जब एक अभिलेखागार अधिकारी को आने वाले कल की तारीख़ वाली चोरी हुई याद मिलती है, तो उसे आधी रात से पहले उस शहर का सच खोजना पड़ता है जहाँ लोग समय बेचते हैं।",
            "setting": "नीऑन की धुंध में डूबा भविष्य का शहर वेरिडिया, जहाँ हर साँस की तरह यादें भी सीलबंद शीशियों में सहेजी जाती हैं।",
            "characters": [
                {"name": "मीरा सोलिस", "role": "याद अभिलेखागार अधिकारी", "trait": "धीमी आवाज़ में भी झूठ पकड़ लेने वाली"},
                {"name": "आरव सेन", "role": "पूर्व संदेशवाहक", "trait": "उसके पास एक पुराना पीतल का कम्पास है"},
                {"name": "निदेशक देवराज", "role": "बाज़ार प्रमुख", "trait": "शांत मुस्कान के पीछे एक गायब दशक छिपाए हुए"},
            ],
        },
    ],
    "cozy_mystery": [
        {
            "title": "उधार चाबियों की किताबों की दुकान",
            "logline": "हर मंगलवार एक पुरानी पहाड़ी किताबों की दुकान के दरवाज़े से एक पीतल की चाबी अंदर सरक आती है—जब तक कि एक चाबी ऐसे कमरे को नहीं खोलती जिसका नक्शे में नाम ही नहीं था।",
            "setting": "देवदार की खुशबू और बारिश की बूंदों से भरा शांत कस्बा शिमलतारा।",
            "characters": [
                {"name": "काव्या जोशी", "role": "किताबों की दुकान की मालकिन", "trait": "हाशिये पर लिखे नोट्स से राज़ समझती है"},
                {"name": "इंस्पेक्टर राघव", "role": "सेवानिवृत्त पुलिस अधिकारी", "trait": "चाय की चुस्की के साथ सबसे पेंचीदा गुत्थी सुलझाते हैं"},
                {"name": "सुमित्रा जी", "role": "डाकघर की वरिष्ठ कर्मचारी", "trait": "तीस साल पुरानी हर चिट्ठी का पता याद रखती हैं"},
            ],
        },
    ],
    "mythic_fantasy": [
        {
            "title": "सोई हुई नदियों का नक्शानवीस",
            "logline": "एक युवा नक्शानवीस जब सदियों पहले खोई हुई नदी को कागज़ पर दोबारा खींच देता है, तो घाट का प्राचीन दीपक-दूत जाग उठता है।",
            "setting": "ताँबे की घंटियों की घाटी, जहाँ कोहरे में पुराने मंदिर और भूले हुए पुल छिपे हैं।",
            "characters": [
                {"name": "आर्यन वत्स", "role": "युवा नक्शानवीस", "trait": "सच की लकीरें खींचने से कभी नहीं डरता"},
                {"name": "नीलाक्षी", "role": "नदी-दीप रक्षिका", "trait": "पहेलियों में बात करती है पर दिल की सच्ची है"},
                {"name": "गुरु कोविद", "role": "सेतु निर्माता", "trait": "पत्थर छूकर उसकी सदियों पुरानी कहानी पढ़ लेते हैं"},
            ],
        },
    ],
    "psych_thriller": [
        {
            "title": "सातवाँ टेप: देवदार भवन",
            "logline": "अपने दूर के चाचा के पहाड़ी बंगले में एक ऑडियो इंजीनियर को सात पुराने कैसेट मिलते हैं—और सातवें टेप में आज की रात के तूफ़ान का हूबहू ज़िक्र दर्ज है।",
            "setting": "समुद्री चट्टान पर बना सन्नाटे से भरा देवदार भवन, जहाँ हर खिड़की से कोहरा भीतर झाँकता है।",
            "characters": [
                {"name": "अनाया वर्मा", "role": "ऑडियो इंजीनियर", "trait": "अफवाहों से ज़्यादा आवाज़ की लहरों पर भरोसा करती है"},
                {"name": "कबीर मालhotra", "role": "बंगले का रखवाला", "trait": "हर कदम से पहले गलियारे की बत्ती जला देता है"},
                {"name": "डॉ. प्रिया नायर", "role": "नींद शोधकर्ता", "trait": "काँपते हाथों से डायरियाँ छोड़ गई थीं"},
            ],
        },
    ],
    "historical_adventure": [
        {
            "title": "लाइटहाउस का गुप्त संदेश",
            "logline": "साल 1923 में एक युवा टेलीग्राफ क्लर्क को एक वीरान द्वीप से आती लालटेन की रोशनी का कोड समझ में आता है—और मानसून से पहले एक खोया हुआ तारा-नक्शा खोजने की दौड़ शुरू होती है।",
            "setting": "केसर बंदरगाह और हवाओं से घिरा लालटेन द्वीपसमूह।",
            "characters": [
                {"name": "देविका राव", "role": "टेलीग्राफ क्लर्क", "trait": "बोलने से तेज़ मोर्स कोड पढ़ लेती है"},
                {"name": "कप्तान विक्रम", "role": "डाक-नाव के नाविक", "trait": "समुद्री ज्वार को किसी भी आदेश से ऊपर रखते हैं"},
                {"name": "प्रोफेसर सेन", "role": "खगोल इतिहासकार", "trait": "पुराने नक्शों के दीवाने"},
            ],
        },
    ],
    "warm_slice_of_life": [
        {
            "title": "रात दो बजे का छत वाला रेडियो",
            "logline": "एक शांत साउंड डिज़ाइनर अपने दादाजी का पुराना रेडियो ट्रांसमीटर फिर से शुरू करता है—और सात रातों तक अनजान कॉलर एक पूरे मोहल्ले के दिल जोड़ देते हैं।",
            "setting": "बारिश से भीगी छत, चमेली की बेलें और दूर जाती रात की रेलगाड़ी की सीटी।",
            "characters": [
                {"name": "रोहन कपूर", "role": "साउंड डिज़ाइनर", "trait": "पुराने रेडियो और टूटी खामोशी दोनों जोड़ता है"},
                {"name": "मीरा सेन", "role": "फूलवाली", "trait": "थके हुए अजनबियों के लिए गेंदे के फूल छोड़ जाती है"},
                {"name": "बैनर्जी दादा", "role": "पूर्व स्टेशन मास्टर", "trait": "हर कॉल को विदा होती रेलगाड़ी की तरह सम्मान देते हैं"},
            ],
        },
    ],
}

_BEATS_EN = [
    "An unexpected arrival disrupts ordinary life and leaves behind the central clue.",
    "The first investigation uncovers a hidden pattern and forces an uneasy alliance.",
    "A bold step deeper into the secret reveals the first assumption was dangerously incomplete.",
    "At the midpoint, a surprising discovery flips the emotional stakes upside down.",
    "Time runs short as the characters decode the true origin of the mystery.",
    "Everything converges on the threshold of the climax, ending on the sharpest cliffhanger yet.",
    "Grand Finale: The truth surfaces, every thread resolves warmly, and a new horizon opens.",
]

_BEATS_HI = [
    "एक अनपेक्षित शुरुआत आम ज़िंदगी को बदल देती है और पहला बड़ा सुराग सामने आता है।",
    "पहली जाँच में एक छिपा हुआ पैटर्न मिलता है और दो अनजान लोग साथ काम करने लगते हैं।",
    "राज़ की परतें खुलने पर पता चलता है कि पहले का अंदाज़ा अधूरा था।",
    "कहानी के मध्य में एक चौंकाने वाला मोड़ पूरे खेल को उलट देता है।",
    "समय कम बचता है और किरदारों को रहस्य की असली जड़ का सामना करना पड़ता है।",
    "सब कुछ चरम पर पहुँचता है और कड़ी एक रोमांचक सवाल पर थम जाती है।",
    "अंतिम कड़ी: पूरा सच सामने आता है, सारे धागे सुकून से जुड़ते हैं और एक नई सुबह खुलती है।",
]

_EP_TITLES_EN = [
    "The First Signal",
    "Echoes in the Margin",
    "What the Tide Kept",
    "The Half-Turned Key",
    "Beneath the Quiet Glass",
    "Before the Bell Strikes",
    "Dawn Over the Open Door",
]

_EP_TITLES_HI = [
    "पहला संकेत",
    "हाशिये की गूँज",
    "लहरों का राज़",
    "आधी घूमी हुई चाबी",
    "शांत काँच के नीचे",
    "घंटी बजने से पहले",
    "खुले दरवाज़े की सुबह",
]


def mock_series_bible(
    *,
    taste: TasteProfile,
    language: str = "en",
    total_episodes: int,
    avoid_titles: list[str],
    queued_idea: dict[str, Any] | None = None,
    story_index: int = 0,
) -> dict[str, Any]:
    is_hi = (language or "en").lower().startswith("hi")
    beats = _BEATS_HI if is_hi else _BEATS_EN

    if queued_idea:
        return {
            "title": queued_idea["title"],
            "logline": queued_idea["premise"],
            "setting": "एक रहस्यमय और भावनात्मक माहौल।" if is_hi else f"An atmospheric world shaped by {taste.mood.lower()}.",
            "characters": [
                {"name": "आर्यन" if is_hi else "Avery Lin", "role": "मुख्य किरदार" if is_hi else "Protagonist", "trait": "जिज्ञासु और निडर" if is_hi else "Driven by curiosity"},
                {"name": "माया" if is_hi else "Julian Cross", "role": "सहयोगी" if is_hi else "Trusted Ally", "trait": "गहरे राज़ जानने वाली" if is_hi else "Keeps crucial secrets"},
            ],
            "arc_outline": [
                f"{'कड़ी' if is_hi else 'Episode'} {i + 1}: {beats[i % len(beats)]}" for i in range(total_episodes)
            ],
        }

    bank = _MOCK_HI if is_hi else _MOCK_EN
    options = bank.get(taste.id) or bank["cozy_mystery"]
    chosen = options[story_index % len(options)]
    title = chosen["title"]
    if title in avoid_titles:
        title = f"{title} — भाग {story_index + 1}" if is_hi else f"{title}: Book {story_index + 1}"

    # Fix tiny typo in Hindi thriller surname cleanly
    chars = []
    for c in chosen["characters"]:
        c_copy = dict(c)
        c_copy["name"] = c_copy["name"].replace("मालhotra", "मल्होत्रा")
        chars.append(c_copy)

    outline = []
    for i in range(total_episodes):
        beat_text = beats[-1] if i == total_episodes - 1 else beats[i % (len(beats) - 1)]
        outline.append(f"{'कड़ी' if is_hi else 'Episode'} {i + 1}: {beat_text}")

    return {
        "title": title,
        "logline": chosen["logline"],
        "setting": chosen["setting"],
        "characters": chars,
        "arc_outline": outline,
    }


def mock_episode(
    *,
    story: dict[str, Any],
    taste: TasteProfile,
    language: str = "en",
    episode_number: int,
    total_episodes: int,
    previous_episode: dict[str, Any] | None,
) -> dict[str, Any]:
    is_hi = (language or "en").lower().startswith("hi")
    chars = story.get("characters") or [{"name": "मुख्य किरदार" if is_hi else "the protagonist", "role": "lead"}]
    lead = chars[0]["name"]
    ally = chars[1]["name"] if len(chars) > 1 else ("एक साथी" if is_hi else "a hesitant ally")
    rival = chars[2]["name"] if len(chars) > 2 else ("अनजान रक्षक" if is_hi else "the unseen keeper")
    titles = _EP_TITLES_HI if is_hi else _EP_TITLES_EN
    ep_title = titles[(episode_number - 1) % len(titles)]
    is_first = episode_number == 1
    is_finale = episode_number >= total_episodes

    outline = story.get("arc_outline", [])
    beat = outline[episode_number - 1] if episode_number - 1 < len(outline) else ("कहानी आगे बढ़ती है।" if is_hi else "The story accelerates.")
    beat_clean = beat.split(":", 1)[-1].strip()

    if is_hi:
        if is_first:
            recap = ""
            opening = (
                f"नमस्कार, और स्वागत है '{story['title']}' की पहली कड़ी में। "
                f"{story['setting']} "
                f"उस शांत रात जब पूरा शहर धीमी रोशनी में सो रहा था, {lead} के कदम अचानक एक अनोखी आहट पर थम गए। "
                f"{story['logline']}"
            )
        else:
            prev_title = previous_episode["title"] if previous_episode else f"कड़ी {episode_number - 1}"
            prev_hook = (previous_episode or {}).get("ending_hook", "एक नया रहस्यमयी दरवाज़ा सामने आया था।")
            recap = f"पिछली कड़ी '{prev_title}' में हमने देखा था कि {prev_hook}"
            opening = (
                f"{recap} "
                f"अब कहानी ठीक उसी पल से आगे बढ़ती है। {lead} ने गहरी साँस लेकर आगे कदम बढ़ाया, "
                f"जबकि {ally} खामोशी में छिपी हर छोटी आवाज़ को ध्यान से सुन रहे थे।"
            )

        middle = (
            f"इस अध्याय में, {beat_clean} "
            f"आस-पास के हर मंज़र में गहराई, जिज्ञासा और भावनात्मक अपनापन घुला हुआ था। "
            f"तभी {ally} को मेज़ के कोने से एक मुड़ा हुआ कागज़ मिला, जिस पर {rival} के पुराने हस्ताक्षर साफ़ नज़र आ रहे थे। "
            f"अब {lead} को समझ आ चुका था कि कल रात का सुराग और आज का सच एक ही धागे से जुड़े हुए हैं। "
            f"दोनों ने मिलकर हर पुरानी याद और निशान को क्रम से रखा, ताकि सुबह होने से पहले पूरी तस्वीर साफ हो सके।"
        )

        if is_finale:
            ending_hook = f"{lead} और {ally} ने सच सबके सामने रखकर '{story['title']}' की कहानी को सुकून के साथ पूरा किया।"
            closing = (
                f"आखिरकार अंतिम दरवाज़ा खुल गया। पूरे सच का सामना करते हुए {rival} ने अपने दिल की सच्चाई कह सुनाई, "
                f"और {lead} ने महसूस किया कि असली दौलत कोई रहस्यमयी चीज़ नहीं, बल्कि वह हौसला है जो इस सफ़र ने सबमें जगाया। "
                f"सुबह की पहली नरम धूप के साथ '{story['title']}' की यह सात कड़ियों की यात्रा यहीं संपन्न होती है। "
                f"हमारे साथ सुनने के लिए दिल से धन्यवाद। कल हम लेकर आएंगे एक बिल्कुल नए शीर्षक के साथ नई ऑडियो कहानी।"
            )
            summary = f"अंतिम कड़ी: {lead} ने '{story['title']}' का पूरा रहस्य सुलझाकर इस {total_episodes}-कड़ियों की कहानी को पूरा किया।"
        else:
            ending_hook = f"ठीक उसी वक्त {lead} को दीवार के पीछे से {rival} की जानी-पहचानी आवाज़ सुनाई दी और एक नया रास्ता खुल गया।"
            closing = (
                f"उन्हें लगा था कि गुत्थी सुलझ चुकी है—तभी {ending_hook} "
                f"कहानी कल इसी मोड़ से आगे बढ़ेगी। सुनना न भूलें '{story['title']}' की अगली कड़ी, एपिसोड {episode_number + 1}।"
            )
            summary = f"कड़ी {episode_number}/{total_episodes}: पिछली घटनाओं से जुड़ते हुए {lead} और {ally} एक नए रहस्य के करीब पहुँचते हैं।"

        running = f"'{story['title']}' (कड़ी {episode_number}/{total_episodes}): {lead} और {ally} लगातार रहस्य सुलझा रहे हैं। ताज़ा मोड़: {ending_hook}"
    else:
        if is_first:
            recap = ""
            opening = (
                f"Welcome to Episode 1 of {story['title']}. "
                f"{story['setting']} "
                f"Before the city settled into silence, {lead} paused beneath a dim lamp and realized "
                f"something impossible had just arrived. {story['logline']}"
            )
        else:
            prev_title = previous_episode["title"] if previous_episode else f"Episode {episode_number - 1}"
            prev_hook = (previous_episode or {}).get("ending_hook", "the mystery deepened at the locked door")
            recap = f"Previously on {story['title']}, in {prev_title}, {prev_hook}"
            opening = (
                f"{recap} "
                f"Now, picking up in the very next heartbeat, {lead} stepped forward while {ally} "
                f"listened closely to the silence stretching across the room."
            )

        middle = (
            f"In this chapter, {beat_clean} "
            f"Every detail around them carried the unmistakable tone of {taste.name.lower()} — {taste.mood.lower()}. "
            f"When {ally} uncovered a folded note bearing {rival}'s quiet initials, the air shifted. "
            f"What had begun as a private question was suddenly linked to every choice they had made since the first night. "
            f"{lead} traced the evidence carefully, piecing together how yesterday's clue pointed directly to tonight's decision."
        )

        if is_finale:
            ending_hook = f"{lead} and {ally} brought the truth into the open, closing {story['title']} with peace and a new beginning."
            closing = (
                f"At long last, the final door swung wide. Faced with the full truth, {rival} lowered the last veil of secrecy, "
                f"and {lead} understood that the real treasure was never the artifact itself, but the courage it woke in everyone who listened. "
                f"With the mystery finally resolved and quiet morning light spilling across {story['setting'].split(',')[0]}, "
                f"{lead} and {ally} stepped forward knowing this chapter was complete. "
                f"Thank you for listening to the finale of {story['title']}. "
                f"Tomorrow, a brand-new seven-episode story begins with a new title and a new world to explore."
            )
            summary = f"Grand finale of {story['title']}: {lead} resolves the central mystery and brings the {total_episodes}-part arc to a satisfying close."
        else:
            ending_hook = (
                f"just as the final clue clicked into place, {lead} noticed a second mark pointing straight toward {rival}'s hidden room — "
                f"and a quiet voice answered from behind the door."
            )
            closing = (
                f"They thought they had finally solved it — until {ending_hook} "
                f"Join us tomorrow for Episode {episode_number + 1} of {story['title']}, "
                f"as the story continues right where tonight leaves off."
            )
            summary = f"Episode {episode_number} of {total_episodes}: Following the previous chapter, {lead} and {ally} uncover a decisive turn leading toward the finale."

        running = (
            f"Through Episode {episode_number} of {total_episodes} in '{story['title']}' ({taste.name}): "
            f"{lead} and {ally} are unraveling the mystery in {story['setting']}. Latest turn: {ending_hook}"
        )

    script = f"{opening}\n\n{middle}\n\n{closing}"
    return {
        "episode_title": ep_title,
        "summary": summary,
        "recap_from_previous": recap,
        "ending_hook": ending_hook,
        "updated_running_summary": running,
        "script_text": script,
    }
