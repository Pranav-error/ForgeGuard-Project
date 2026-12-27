import subprocess, sys, os
import soundfile as sf
from kokoro_onnx import Kokoro
M = os.path.dirname(os.getcwd()) + "/kokoro-model/"
k = Kokoro(M + "kokoro-v1.0.int8.onnx", M + "voices-v1.0.bin")
def run(*a): return subprocess.run(a, check=True, capture_output=True, text=True).stdout
N = os.path.expanduser("~/Documents/ForgeGuard-notes/")
S = [(0.3,"This is ForgeGuard, our college major project. It answers one question. Is this document real?"),
 (8.3,"We start as a verifier, the person who checks documents. First we create an account, and then sign in with the same email and password."),
 (22.3,"A new dashboard is empty, and shows three steps."),
 (28.3,"Step one is to register the signer's genuine signature. Later documents are compared with it."),
 (38.3,"Step two. We upload a genuine identity card, and give the same signer I D."),
 (48.2,"It is marked genuine, with a score and a reason."),
 (54.2,"Now the same card with a forged signature."),
 (60.3,"It is not accepted. The signature check fails."),
 (66.3,"Next, a card where one region has been edited."),
 (74.3,"The heat map outlines the edited region."),
 (82.2,"A report can be downloaded."),
 (88.2,"Step three checks many files together."),
 (92.3,"These are invoices, with no signature, so we leave the signer I D empty."),
 (102.3,"One invoice has a wrong total, and only that one fails the arithmetic check. The other is still flagged, because our tamper model can raise false alarms."),
 (112.3,"History keeps every result."),
 (116.3,"Each one opens to show its reason and scores."),
 (124.3,"Analytics summarises the verdicts and average scores."),
 (136.3,"Now the administrator signs in."),
 (148.3,"The audit log records each step, and the integrity check confirms that the hash chain is unbroken.")]
V, rate = sys.argv[1], sys.argv[2]
END = 159.32
inputs, filt, over = [], [], []
for i,(t,x) in enumerate(S):
    wav, sr = k.create(x.replace("I D","ID"), voice=V, speed=float(rate), lang="en-us")
    sf.write(f"{i}.wav", wav, sr)
    d = float(run("ffprobe","-v","error","-show_entries","format=duration","-of","csv=p=0",f"{i}.wav"))
    nxt = S[i+1][0] if i+1 < len(S) else END
    if t+d > nxt-0.15: over.append((i, round(d,1), round(nxt-t,1)))
    inputs += ["-i",f"{i}.wav"]; filt.append(f"[{i+1}]adelay={int(t*1000)}:all=1[a{i}]")
print("too long:", over)
if over: sys.exit()
mix = "".join(f"[a{i}]" for i in range(len(S))) + f"amix=inputs={len(S)}:normalize=0,loudnorm=I=-16:TP=-1.5,apad[a]"
run("ffmpeg","-loglevel","error","-y","-i",N+"forgeguard-demo.mp4",*inputs,"-filter_complex",";".join(filt)+";"+mix,
    "-map","0:v","-map","[a]","-c:v","copy","-c:a","aac","-b:a","160k","-ar","48000","-shortest","-movflags","+faststart",N+"forgeguard-demo-voiceover.mp4")
open(N+"forgeguard-demo-script.txt","w").write("".join(f"{int(t)//60}:{int(t)%60:02d}  {x}\n" for t,x in S))
