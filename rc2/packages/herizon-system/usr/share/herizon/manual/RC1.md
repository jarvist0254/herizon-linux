# Herizon Linux by JE Horizon · RC1

## Cybersecurity and system administration

Ask “What is red teaming?”, “How do I check local listening ports?” or “How can I review failed SSH logins?” Herizon explains the commands. It does not run these checks for you. Local journal visibility depends on your permissions. A listening socket alone does not establish network exposure. Keep credentials, tokens and personal logs out of chat. For hands-on exercises, work in an isolated lab with authorized systems.

## What Herizon can and cannot do

Herizon Chat uses the local Qwen3 0.6B model. Try a short question about the desktop, a calculation, a checklist or a note. Type “Manual:” before a question to search the installed guide. Herizon may make mistakes. It can misunderstand long instructions, invent facts or miss details. Check important answers against the manual or another trusted source. Read scripts before running them. A draft is not proof that a task was completed. Local chat does not check the live internet. Use online research separately when you need current information.

## Everyday questions

Try “What is 15% of 85?” or “Convert 32 F to C”. Chat can also sort lists, shift a clock time, draft a short invitation or turn a list into a checklist. Local reference answers cover selected topics. For a fact you need to verify, use online research and read the source. A reply alone does not mean Chat sent a message, installed software or changed a setting.

## Planning with /goal

If a generated plan repeats itself or drifts off topic, Herizon may offer a labeled built-in planning guide with milestones and checks. It is a starting point. Read it and supply missing details before acting. Sensitive or unsupported requests can pause without an output file.

## Saved memories

Type “Remember that my project is Cedar” to save a detail for future chats. Ask “What is my project?” or “Show memories”. Repeat the save command to replace the value. “Forget my project” removes one detail. “Forget all saved memories” clears these facts and working context. New chat keeps saved memories. Facts are stored as readable text in the account’s private state folder, normally ~/.local/state/herizon/haven-memory/facts.json. They are separate from chat history. Avoid saving sensitive details. Anyone with access to your account can read this file.

## Draft a script with /goal

In Chat, try “/goal create a Python file inventory with duplicate detection”, “/goal summarize a CSV in Markdown” or “/goal write a Bash system health report”. These reports use built-in templates. Other goals can use local model drafts. Type “/goal list” to find a goal ID, then use “/goal status ID”, “/goal cancel ID” or “/goal resume ID”. Drafts stay under ~/.local/state/herizon/goals. A syntax check cannot verify what a script will do. Read the file before running it. Herizon does not run these scripts for you.

## Conversions without internet access

Ask “How many hours in a day?” and then “In minutes?” for the same duration. A standard day has 24 hours or 1,440 minutes. Specify a common year or a leap year for calendar conversions. You can also convert lengths and weights, or ask “What is 7 times 8?”

## Conversation memory and privacy

Chat uses a 4,096-token working window that includes instructions and reply space. It keeps up to ten recent exchanges in memory. Older messages drop out as space runs low. Try “My project is Cedar”, “Actually, my project is Indigo”, then “What is my project?” Short details such as a name, project or deadline can stay in this chat after older exchanges drop out. Type “new chat” to clear working context. Pausing assistance also clears it. Saved history is controlled separately in Settings. Do not share passwords or private information. Online research includes checks for common secrets but cannot detect everything. Review the text before sending.

## Meet Herizon Chat

Herizon Chat is the local AI assistant in Herizon Linux by JE Horizon. JE Horizon LLC, founded by Thomas D. Jarvis, integrated the Qwen3 0.6B Q8_0 model from the Qwen team at Alibaba Cloud. The model and license are in /opt/herizon/controller. See QWEN.md for credits. It uses the CPU and works offline without an account. Online research is optional. Open Chat and ask “Who are you?” or “Manual: how do I change search scope?” Chat uses local product information for identity questions and a calculator for simple two-number arithmetic, such as “17 times 6”. Other generated answers can contain errors. Verify commands before use. See /opt/herizon/controller/HAVEN.md for model details.

## Ask the offline manual

Start a Chat question with “Manual:” to search the installed guide. Try “Manual: how do I use Gaming mode?” or “Manual: how do I change search scope?” The onboard Q-RAG index retrieves local passages. Chat displays the top verified excerpt, its file, line and heading without waiting for model startup. No settings change. If no verified passage is available, try another term or open Manual. Manual mode uses no web service or personal folders.

## Read-only terminal commands

To see where you are in a terminal, use pwd. It prints the current working directory. The cd command changes directories. Use df -h to see disk space, free -h for memory and uname -r for the running kernel version. Ask Chat which command to use, or add “just the command” for a short answer. Herizon does not run a command by explaining it.

## Chat help and permissions

Choose Manual in Chat to read the installed guide without a browser. Enter a phrase and select Find next. With Chat enabled, type “open manual”, “open chat settings” or “open search scope”. These shortcuts open local windows without asking the model. For folder access choose Settings → Native search scope…, select Restricted, review folders and exclusions, then use Apply as owner. Opening a dialog never changes permissions. For terminal help run herizon-manual --text.

## Updating Debian packages

Save your work and connect to the internet. Open a terminal and run sudo apt update to refresh package lists. This step installs nothing. If a repository reports an error or a signature check fails, stop and resolve it first. Run apt list --upgradable to see available updates. Run sudo apt upgrade to review and install the proposed updates. Read the summary before accepting. Restart after a kernel update. These commands use the repositories configured on your system and keep your current Debian release.

## Checking your Herizon RC1 installation

Back up your files before updating. Use the signed Herizon channel for release updates. The RC1 packages for beta 1.2 verify and reuse your existing Qwen3 0.6B Q8_0 model. If you customized the controller, keep a backup and restore the original model, notices and configuration before upgrading. If you created your own /opt/herizon/controller/QWEN.md, save a copy outside the controller folder and move the original out of the way first. After reboot, run cat /etc/os-release and look for 1.2.4.1-rc.1. Run dpkg-query -W herizon-system herizon-runtime herizon-development-tools herizon-cybersecurity-tools and check that all four show 1.2.4.1~rc.1-1. Run dpkg --audit and investigate any output before continuing. Open Chat and enable the local assistant. Ask “What model do you use?”, then ask “Manual: how do I change search scope?” and open the cited section. Check your saved files and settings before removing your backup.

## Checking settings and updates

Unreadable settings, symbolic links and special files fall back to Automatic. Supply only one option to herizon-performance. The offline installer rejects extra arguments and checks the final version and installed state of all four packages. If the package audit reports a problem, review its output before proceeding.

## Herizon Adaptive Performance

Open Applications → Settings → Herizon Adaptive Performance or run herizon-performance. Choose a mode and select Apply settings. Check available memory, head thread count, idle policy and local troubleshooting suggestions. This utility works without enabling the AI assistant. It does not upload readings or change system-wide CPU settings.

## Choose a performance mode

Automatic is the default. It reduces AI work on battery power, when memory runs low, at high reported temperatures, or on machines with at most two available CPUs or 4 GiB of memory. Economy keeps the lower CPU budget. Choose Gaming before starting a game to reduce AI CPU use and release idle workers sooner. Switch back to Automatic afterwards. Off restores standard AI resource settings. Use the separate assistant switch to disable AI entirely.

## Command line and timing

Run herizon-performance status for local JSON diagnostics. Set a mode with herizon-performance auto, herizon-performance eco, herizon-performance game or herizon-performance off. Settings apply to your account. Head workers refresh the thread budget on requests after a short delay. A running chat controller takes its new CPU budget when restarted. Toggle the assistant off and back on after finishing current work to restart immediately.

## Memory, power and temperature

Constrained mode targets one thread for the specialist heads and one for a newly started controller. Otherwise the limits are two and four respectively, bounded by available CPUs. After about 30 seconds of inactivity, Gaming, low memory or a thermal zone at 85 °C or above can release the assistant workers. Battery, Economy and smaller machines use about five minutes. Checks occur every 30 seconds. Active requests finish first. A later query reloads the models and may take several seconds. Missing sensors cannot trigger their corresponding optimizations.

## Local diagnostics

The panel suggests steps for low memory, high temperature, a discharging battery or less than 2 GiB free on the home volume. Review the advice before taking action. For a broader local report run herizon-checkup. Run herizon test to check the assistant. The panel never deletes files, stops other applications or changes fan settings.

## Background search

The system indexer checks hardware conditions independently of your personal mode. Under pressure it processes up to 32 queued entries per batch and yields between batches. New files can take longer to appear. Paused indexing checks less frequently. Changing the desktop mode does not override the system service.

## Optional application warming

Select Warm frequent apps and apply before your next Xfce login. In Automatic mode, after a 90-second delay and only under light load, Herizon uses local App Finder history to request caching for up to three supported program files used at least twice. It reads up to 1 MiB per program without launching it or opening your documents. It skips unsupported apps, busy machines and constrained profiles. Clear the checkbox and apply to opt out. This is off by default.

## Local intelligence and updates

Twelve specialist heads and one router share work within each request. The heads advise on intent, document type, relevance, compatibility, errors and recovery. They cannot grant permission to act. Quantized weights reduce disk usage. Qwen3 0.6B is the separate on-device language model. It runs offline. The separate Herizon Adaptive Performance manager controls resource use. App Pack checks stream large downloads, session checks avoid redundant writes, and new installations can share identical offline archives. Existing installed caches are left intact.

## Upgrading from Beta 1.2

Back up personal files and take a snapshot before upgrading. Install the four signed Herizon updates together. If the channel is disabled, follow the signed instructions at https://jehorizon.com/herizon-linux/apt/BOOTSTRAP.txt after verifying the detached signature with the installed Herizon archive key. Cancel if you see a signature error, a requested package removal or an unexpected version. Restart and check the release in /etc/os-release. Keep your backup until you have checked your files and settings.
