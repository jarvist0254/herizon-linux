# Herizon live image facts

Base platform and distribution: The console is based on Debian 13.
Graphical desktop included: Yes, Xfce.
System installer included: No.
Default trained inference device: CPU.
Trained advisory outputs included: 14, including the shared-encoder OS route output.
Trained backbones: 2, plus one routing extension that shares the semantic encoder.
Main controller: separate pretrained Qwen3-0.6B Q8_0; the trained heads are advisory.
AI assistance starts off and loads models only when enabled and asked a question.
Optional apps: 200 direct Debian package selections, core plus nine offline packs.
Network required for shipped model inference: No.
Live overlay persistence after shutdown: No.
Model production qualification: NOT_CHECKED.
