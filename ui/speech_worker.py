"""One job of ui/speech.py in a process of its own, so its memory is given back when it ends:
    python -I speech_worker.py LIB     a JSON job on stdin, one JSON object on stdout"""
import json
import os
import sys

sys.path.insert(0, sys.argv[1])


def fetch(j):
    """the model's folder: the copy the Hugging Face cache already holds, else the reviewed revision downloaded"""
    from huggingface_hub import snapshot_download
    try:
        path = snapshot_download(j["repo"], local_files_only=True)
        if os.path.isfile(os.path.join(path, "model.bin")):
            return {"path": path}
    except Exception:   # noqa: BLE001 - not there, whatever the library calls it
        pass
    return {"path": snapshot_download(j["repo"], revision=j["revision"])}


def listen(j):
    # shortcut: CPU only, add CUDA when recordings are long enough to wait for (the card is the chat model's)
    from faster_whisper import WhisperModel
    model = WhisperModel(j["model"], device="cpu", compute_type="int8", cpu_threads=os.cpu_count() or 4)
    parts, info = model.transcribe(j["file"], vad_filter=True)
    lines = ["[%d:%02d] %s" % (p.start // 60, p.start % 60, p.text.strip()) for p in parts]
    return {"text": "\n".join(lines), "language": info.language, "seconds": info.duration}


def translate(j):
    import ctranslate2
    from tokenizers import Tokenizer
    tok = Tokenizer.from_file(os.path.join(j["model"], "tokenizer.json"))
    for code in (j["from"], j["to"]):
        if tok.token_to_id(code) is None:
            raise ValueError("no language " + code)
    model = ctranslate2.Translator(j["model"], device="cpu", compute_type="int8", intra_threads=os.cpu_count() or 4)
    out = []
    for line in j["lines"]:
        if not line.strip():
            out.append("")
            continue
        words = tok.encode(line, add_special_tokens=False).tokens
        # the model holds 512 tokens and is trained on sentences
        batch = [[j["from"]] + words[i:i + 400] + ["</s>"] for i in range(0, len(words), 400)]
        got = model.translate_batch(batch, target_prefix=[[j["to"]]] * len(batch), beam_size=4, max_decoding_length=512)
        out.append(" ".join(tok.decode([tok.token_to_id(t) for t in g.hypotheses[0][1:]]) for g in got))
    return {"text": "\n".join(out)}


if __name__ == "__main__":
    job = json.load(sys.stdin)
    try:
        result = {"fetch": fetch, "listen": listen, "translate": translate}[job["do"]](job)
    except Exception as e:   # noqa: BLE001 - said to the page
        result = {"error": "%s: %s" % (type(e).__name__, str(e)[:400])}
    print("\n" + json.dumps(result))
