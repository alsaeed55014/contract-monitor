# -*- coding: utf-8 -*-
"""
Generate a crisp, loud luxury 3-note bell chime (C5 -> G5 -> C6) matching
the web app's notification sound, saved to android_app/app/src/main/res/raw/notif_chime.wav.
"""
import math
import os
import struct
import wave

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
RAW_DIR = os.path.normpath(os.path.join(SCRIPT_DIR, "..", "app", "src", "main", "res", "raw"))
OUT_WAV = os.path.join(RAW_DIR, "notif_chime.wav")


def main():
    os.makedirs(RAW_DIR, exist_ok=True)
    sample_rate = 22050
    duration = 1.25
    total_samples = int(sample_rate * duration)

    # Signature 3-note executive chime matching app.py (C5 -> G5 -> C6) + subtle octave shimmer
    notes = [
        (523.25, 0.00, 0.85, 0.42),  # C5
        (783.99, 0.11, 0.80, 0.40),  # G5
        (1046.50, 0.22, 0.90, 0.45), # C6
        (1567.98, 0.22, 0.45, 0.14), # G6 bell sparkle
    ]

    buf = [0.0] * total_samples
    for freq, start_s, dur_s, amp in notes:
        start_i = int(start_s * sample_rate)
        end_i = min(total_samples, int((start_s + dur_s) * sample_rate))
        attack = max(1, int(0.008 * sample_rate))
        for i in range(start_i, end_i):
            t = (i - start_i) / float(sample_rate)
            # Smooth fast attack + natural exponential bell decay
            env = min(1.0, (i - start_i) / float(attack)) * math.exp(-4.2 * t / dur_s)
            # Fundamental + gentle 2nd harmonic for crisp mobile speaker audibility
            val = (
                math.sin(2.0 * math.pi * freq * t)
                + 0.25 * math.sin(2.0 * math.pi * (freq * 2.0) * t) * math.exp(-7.0 * t)
            )
            buf[i] += amp * env * val

    # Normalize cleanly to -1.5 dBFS so it is loud and clear on phone speakers without clipping
    peak = max(abs(x) for x in buf) or 1.0
    scale = 0.88 / peak
    pcm = bytearray()
    for x in buf:
        s16 = max(-32767, min(32767, int(x * scale * 32767.0)))
        pcm.extend(struct.pack("<h", s16))

    with wave.open(OUT_WAV, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(pcm))

    print(f"Generated {OUT_WAV} ({os.path.getsize(OUT_WAV)} bytes)")


if __name__ == "__main__":
    main()
