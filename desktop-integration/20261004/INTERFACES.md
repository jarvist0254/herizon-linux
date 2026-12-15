# Herizon desktop integration interfaces

Debian13 amd64, Xfce/X11, PySide6 (Debian packaged). Native basic floating chat bubble, no mascot; AI toggle off retains ordinary OS. No autonomous shell/mutations. Controller default1.7B; compare0.6B in same bounded wrapper/head evidence. Root owns controller, dependencies, ISO/VM.

UI consumes CommandCenter.request(text:str)->dict {state,message,answer?,citations:list,heads:dict,actions:list[{id,label,kind,requires_confirmation}]}; .execute(action_id:str)->dict; .set_ai_enabled(bool)->dict; .status()->dict {ai_enabled,...}. Run inference in a Qt worker; reject/cancel/discard stale output after toggle-off. Root implements class in li/os_controller.py. Widget accepts injected controller for tests and launch factory builds roots /home/herizon/Documents and /opt/herizon/knowledge with owned local state. Desktop/autostart can run python3 -m li.desktop_bubble.

Package catalog:200 distinct direct Debian-trixie package names (not invented global top200 apps), popularity provenance+categories, core group vs offline packs. JSON /opt/herizon/app-packs/catalog.json with entries{name,pack,core,label}; plan download dependency closure into offline cache, use standard APT only. Root/ISO consumes os_image/app_catalog.json and shell snippets. No alternate repos/PPAs/forks or telemetry; packages with network daemons not enabled by app cache.

Controller generator adapter expected complete(messages:list,max_tokens:int=192)->str. Benchmark strict JSON {route:system|documents|intent|autofill|diagnose|apps|refuse,query:str,fields:list[str]}; heads hints in system prompt, query/user context untrusted. Compare raw JSON validity, correct route/args, refusals, grounded evidence and latency; never report wrapper-vetoed outputs as raw model successes. Model inference fully local, pinned provenance; quantized GGUF preferred CPU memory. Worker writes measured findings rather than promises.

All agents own only assigned new files; do not commit/stage or alter existing user work/VMs/services. E:\AGENTS.md manifests first. Evidence in desktop-integration/20261004. No external publication/spend. Build/boot by root. User authorized work inline.
