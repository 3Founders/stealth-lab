# Run inside WSL: python3 make_voice.py  (from /mnt/c/Users/user/stealth-lab/video/kell-ways-film)
# One HeyGen TTS file per line, Janet (the October film's voice); skips lines already made.
import json, os, subprocess, urllib.request

VOICE = "4270665fc47f44aa989c093bb3dc2b99"
os.makedirs("assets/voice", exist_ok=True)
out = {}
if os.path.exists("assets/voice/durations.json"):
    out = json.load(open("assets/voice/durations.json"))
for vid, text in json.load(open("voice_lines.json")):
    wav = f"assets/voice/{vid}.wav"
    if vid in out and os.path.exists(wav):
        continue
    r = subprocess.run([os.path.expanduser("~/.local/bin/heygen"), "voice", "speech", "create", "--data", json.dumps({"voice_id": VOICE, "text": text})],
                       capture_output=True, text=True, check=True)
    d = json.loads(r.stdout)["data"]
    urllib.request.urlretrieve(d["audio_url"], wav)
    out[vid] = {"duration": d["duration"], "text": text, "words": d.get("word_timestamps", [])}
    json.dump(out, open("assets/voice/durations.json", "w"), indent=1)
    print(vid, round(d["duration"], 2))
