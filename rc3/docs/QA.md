# Herizon private chat validation

This working tree is an offline repair based on files extracted from the four RC3 package revision 5 archives. The product version remains Herizon 1.2.4.1-rc.3. The local candidate package revision is 10. No release channel, signing service or download page is involved.

## What to check

Use a disposable VM with no NIC. Do not run guest-only fault or voice tests on an ordinary workstation. The QA bridge is carried on a second read-only test CD. It is separate from the ISO, never installed as a service, and started only inside the disposable guest. The bridge supplies a local console to the signed-in user. The GUI test uses the real entry, Send button, confirmations and visible transcript over AT-SPI and X11. The terminal test launches the packaged herizon executable under a new PTY.

Reproduce the observed issue on the original RC3 image first, including a greeting followed by an identity question, and script creation followed by a bare confirmation and a status question. Preserve the failed transcript. A useful comparison requires the same Qwen GGUF, registry and CPU backend. A friendly greeting or a generated-looking code block alone does not establish model use.

## Candidate preparation

Run from this directory in PowerShell on the build workstation. The builder reads verified RC3-5 inputs from the adjacent prep tree. The remaster VM uses a temporary snapshot, the original ISO read-only, and a fresh export file. Only run one lab VM at a time. The label below must be unused for a fresh build.

```powershell
python -B -m unittest discover -s tests -p 'test_build*.py'
git diff --check
python -B tools/build_chat.py build build-chat16
python -B tools/build_chat.py verify build-chat16
python -B tools/remaster_chat.py prepare build-chat16
python -B tools/remaster_chat.py run build-chat16
```

The output is under work/build-chat16. Preserve provenance.json, iso-proof.json and SHA256SUMS with the private ISO. The approved third-party NOCA executable is a separate dependency. Do not add it to the installation media.

## Live and installed interactions

Start `python -B tools/pristine.py build-chat16 cleanlive16`. The default herizon live account is unprivileged. Do not assume it can run a root test bridge.

1. Before instrumentation, click Chat and send hi followed by your name?. Capture the screen with `python -B tools/console.py cleanlive16 @cold-name`. In this VM the separate live QA medium is a 64 MiB FAT image file. It is never a host device. Run `python -B tools/live_media.py prepare` and then its attach action.
2. Check the new guest block device by its P0QA label, size and type. Mount it with udisksctl as the live user. From /tmp run `tar xf /media/herizon/P0QA/RUN.TAR` to extract the tools to a new /tmp/p0 folder. Then run `bash p0/live_qa.sh`. It records hashes, status, screenshots, visible replies and journal metadata for the real live clients.
3. Wait for GUI_FINISHED, PTY_FINISHED and the shell prompt. Unmount P0QA normally with udisksctl. Run the live_media.py actions detach, release and collect in order. The evidence folders are livegui16, liveterm16 and cleanlive16. Check that only the blank 48 GiB virtual disk remains writable.
4. Use the normal graphical installer on that empty QEMU disk. Choose Desktop, create disposable user review3 with a new local test password, finish and allow the VM to shut down. Boot the installed disk with `python -B tools/pristine.py build-chat16 cleaninst16 cleanlive16`. The boot ISO is detached. Log in, finish first-run setup, and check lsblk before loading the labinstalled action from the second optical device with the QA account's own sudo access.
5. Run `python -B tools/verify_install.py cleaninst16 build-chat16`. Check the serving files, version, package manager audit, local model and backend before restarting services or adding an optional controller. Open XFCE Terminal as review3, start herizon and type the reported sequence. Capture normal first-launch behavior.
6. For request IDs, run `systemctl --user set-environment HERIZON_CHAT_METRICS=1` and restart the user assistant service in the disposable guest. Record only controlled test conversations. Run each installed suite in tests/conversations.json using `python -B tools/interact.py cleaninst16 SUITE UNIQUE-TAG`. Only run the three optional suites after verifying the missing-controller behavior and installing the separately verified dependency in this disposable VM.
7. Run `python -B tools/oldtests.py cleaninst16 legacy`. The staged checks in tools/trial.py test a temporary source tree. For installed unit checks use its --stage option to transfer tests, switch to the tests directory with PYTHONPATH=/opt/herizon:/opt/herizon/python and QT_QPA_PLATFORM=offscreen, verify the imported module location, and run `python3 -B -m unittest discover -s . -p 'test_*.py' -v`. For crash testing, tools/faults.py is restricted to the isolated review3 image and must restore the original model inode and checksum.
8. For virtual speech run `python -B tools/run_voice.py cleaninst16 voicegui gui` and `python -B tools/run_voice.py cleaninst16 voiceterm terminal` separately. Count recognition, user-selected corrections, negative controls and backend actions separately. An unavailable adapter is an expected error in stock tests. The controller's isolated empty Mousepad, the synthetic three-field self-test and the real desktop approval are different tests.

## Check results

- Run python -B tools/chat_audit.py with ordered SUITE=TAG pairs. It renders full transcripts and checks echoed inputs, source previews, SHA-256, lengths and approvals. Run python -B tools/check_behavior.py on that index. It checks named conditions and independent expected program output. Inspect each failure and read the general answers in context. The checks never score the factual accuracy of open-ended text.
- In the clean installed VM run tools/verify_artifacts.py with the VM name, a new evidence tag and the tags of all trials which created Python drafts. It rehashes the private files, checks each Desktop destination against the actual approval and enumerates unexpected Python files. The copies in the evidence directory have a .txt suffix.
- To test the visible command picker, copy test_picker_gui.py beside gui_e2e.py in the guest. Run it as the graphical user with a new tag. It records the full list, selects entries using Tab and Return and compares every listed command with the result of sending /help.
- In the host environment run python -B -m unittest discover -s tests -p "test_build_*.py" -v. Test files outside this pattern require the offline Linux guest. Host checks and source-level tests must not be added to the real interaction counts.

## Additional trials and failure cases

The 46 suites in tests/conversations.json contain 1231 real client turns. The live pair and optional controller cases are included. The switch, verbs, names and ideas suites test failure isolation, ordinary project questions, corrections, and repeated delegation. Use an empty Desktop at the start. Run tty-holdout after tty-project has successfully saved backwards.py. The second goal must refuse a different source for the occupied name. Compare the final file against the earlier approval. Keep timeout and resume trials separate from these totals.

For the missing model trial run `python -B tools/client_outage.py cleaninst16 gui g-outage` and then `python -B tools/client_outage.py cleaninst16 pty t-outage`. The script checks the isolated system and original model checksum. It temporarily renames the verified file in place, restarts only the user assistant, verifies both the UI and the service see the missing asset, and restores and rechecks the same inode and digest in a finally block. A temporary bind mount in the test bridge alone cannot simulate a missing backend file because this service runs in a separate mount namespace.

Keep the live terminal open for timeout trials. Delay the Desktop approval past one minute and a Python save past 15 minutes. Confirm both are refused. For resume, close the original terminal, start herizon --resume SESSION and ask for the project list. A plain run must have no authority. Reopen with /goal resume ID, inspect and approve a new test, then /new and confirm the old project cannot be reopened there.

The audio driver stores the exact eSpeak NG waveform in /tmp/terra/test-wav on the disposable test system. The first submission writes and reads the clip. Later identical inputs replay the original file. Nothing records a physical microphone. While that guest is running use `python -B tools/voice_report.py cleaninst16 TAG1 TAG2 ...` with the actual run tags. To render an existing capture replace the VM name with offline. This checks WAV and PCM hashes and links the clips to recognition, review, cancellation and result events.

For the independent raw decoder comparison use tools/installed_probe.py as the non-root guest user with PYTHONPATH=/opt/herizon:/opt/herizon/python. Stop the service only on the idle, disconnected QA guest while running this extra probe and restore it immediately afterwards. It starts its own verified process. No real chat is loaded. The traces include the original greeting in a controlled reference prompt, the installed context filter, returned text, progressive text, tokenizer checks, finish reasons and the server template. These extra observations do not add to real GUI or terminal counts.

## Mixed conversations

Run tty-mixed and gui-mixed in addition to the project cases. Change the subject during clarification, come back to the original program, review a run and decline a save. On the next program ask what you requested after running it. Confirm the answer refers to the requested operation and excludes the test input. Inspect the code, vary the wording, ask a technical question, and reset. There should be no active Python project after reset. Compare with tty-repair and gui-repair on separate clients. Inspect both invalid and valid outputs from the newly reviewed revision.

## Hardware follow-up

A human must still test a physical microphone, a real desktop and boot on independent hardware. Use a verified private test copy only after the owner authorizes hardware work. Repeat the user-facing sequences in tests/conversations.json without the QA bridge, keep the spoken transcript alongside the actual reply, confirm approved actions visibly and check refusal, cancel and reopen. Do not give release approval based on this VM procedure.

The paired-subject suites give each client different objects. Check the original and updated names, an unknown descriptor, ambiguity between two subjects, a different question and /new. Verify the direct user statements are carried forward and the desktop can be closed and reopened. Keep the separate follow-up conversations about reasoning errors even when the answer stays wrong. The wrapper tests cannot establish general knowledge accuracy.

## Prior messages and questions

Use tty-recall and gui-recall in the installed guest. Check the actual user words in the response to each history query. Keep slash commands out of the saved conversation, distinguish a question from a more recent remark and avoid inventing a topic after /new. Check the case where a second client loads a previously retained natural-language capability question. After each long session, resume its exact ID. The first terminal follow-up asks about the last question before a status check. Since the check is outside the retained conversation, the response should acknowledge this and quote only the last known question. Do not infer an event boundary from a log.

Keep heuristic recall, local model responses and command receipts distinct when reviewing the transcripts.

## Spoken phrasing and microphone checks

Run tty-spoken and gui-spoken as t-spoken16 and g-spoken16 on a fresh installed guest. Both use a test-only account for three reviewed runs each. Invoke python -B tools/check_spoken.py t-spoken16 g-spoken16 and compare each chosen program with its actual output. Confirm that the source preview, reviewed source and signed build refer to this candidate. Never count a cancelled editor request as an opened editor.

Repeat the desktop and terminal voice trials before and after the optional controller test. Use the separate microphone tests for default selection, headset playback with another default input, stale selection, a playback monitor, explicit inputs, mute, zero volume, disconnect, cancellation and recovery. Inspect the meter, countdown, Input Devices shortcut and unsent text. Test normal human speech through the same capture path and keep the reference, raw transcript and proposed alternative distinct. Human recordings and audio devices stay outside the ISO. Virtual testing cannot establish physical jack wiring, Bluetooth profiles or the actual acoustics of a user's microphone.

## Spoken names and multi-turn script requests

Run tty-identity, gui-identity, tty-casual and gui-casual as t-identity16, g-identity16, t-casual16 and g-casual16. Use the isolated QA account. Check the resulting transcripts with 'python -B tools/check_identity.py t-identity16 g-identity16 t-casual16 g-casual16'. These trials include a suggestion heard through Mic, a user correction, remembering both participants, a follow-up on a generated Python draft, isolated execution with an approved input and separate cancellations. Check the microphone through the graphical client independently. A typed prompt alone cannot establish that speech works.

## Checking the microphone after Done

Use a virtual input in a disposable VM. Record a sentence, press Done and hold the final device query for 21 seconds. Check that the recorder has stopped and the lock is free before the delay. The original sentence must then appear for review without a second recording. Cancel during the wait and confirm there is no transcript. Remove the input during another wait and confirm recognition never runs. Keep the three-second budget for opening a mic and the seven-second limit on capture. Test silence, dead inputs and explicit selection separately.

## Interrupted speech

Play two phrases through the selected input. Pause the virtual audio service during the second phrase. If the stream stops delivering samples for more than half a second while listening, Herizon must give an interruption message and keep the composer unchanged. A pause after the recorder stops should still deliver the complete sentence once the same device is verified. Check both Done and automatic stop. Check that an ordinary silent room, which continues to produce samples, does not trigger the interruption warning.

## Conversational follow-ups

On a fresh session in each client ask who you are talking to, introduce yourself and another person, then correct their relationship to you. Verify both names and the corrected relationship. Check that neither a rejected suggestion nor an adjective becomes your name. Reset and verify isolation.

Give two separate project requirements. Ask an unrelated question and come back to the projects without naming one. Verify that Herizon asks which project you meant, accepts a short clarification and uses the corresponding requirement. No file or executable goal should be inferred from the description.

Ask for a Python script by topic only. Supply two numeric inputs and the expected calculation, ask to see the code, then ask to run it with labeled sample values. Read the actual input, preview and digest before approving. Compare an approved test with a declined test. Ask several follow-up questions about what actually ran and whether anything was saved. Verify answers against the files and results, including after a rejected request. Check ambiguous labels and switched field order.
