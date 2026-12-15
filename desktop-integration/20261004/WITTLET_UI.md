# Wittlet UI pattern notes and Linux bubble result

## Reference and design

Read the live source at `E:\JE_Horizon\impl\WITTLET_WORLDS_RELEASE_20260924` using its README and `avatar_app_qt.py` (`ChatPanel`, send/cancel, toggle, topmost). Borrowed the separate floating chat toggle and compact panel. The Linux UI uses charcoal/blue, a cyan status/action color, and Noto Sans; it has no character, tray, licensing, or model selector.

## Behavior

`li/desktop_bubble.py` exposes `DesktopBubble(controller)` and `python -m li.desktop_bubble`. The factory constructs root-owned `CommandCenter(roots=[/home/herizon/Documents, /opt/herizon/knowledge], state_dir=~/.local/state/herizon)`. Startup reads `status().ai_enabled`, restores the toggle, and defaults missing state to off; it does not change persisted state. Construction/status do not load a model in the UI.

Controller calls run on daemon workers and return through Qt signals. Cancel calls optional `controller.cancel_pending()`, invalidates the generation, and discards late results. AI-off also discards pending replies and clears offered actions. Shutdown invalidates replies and calls optional `cancel_pending()` then optional `close()` in a worker, without forcing the persisted toggle off. Bubble and hide controls remain usable with AI off. Controller actions need a user click; `requires_confirmation` actions also need an affirmative dialog. The UI has no shell/subprocess execution.

The interface has no cancellation token on `request(text)`. If `cancel_pending()` is absent or cannot interrupt the controller call, Cancel suppresses delivery and keeps another request from overlapping until the old worker returns. Root's controller should make `cancel_pending()` quick and safe during a running request; `close()` owns backend cleanup.

## QA

The transcript displays verified action `observed_text` with a 6,000-character bound and explicit truncation. Citation dictionaries are rendered as `path:start-end` plus a bounded excerpt when no answer text is available; internal dict representations are not shown. Startup restoration of saved AI-on is tested without calling `set_ai_enabled()`.

Windows: `QT_QPA_PLATFORM=offscreen python -m pytest tests/test_desktop_bubble.py -q` — **7 passed**.

Linux: the new `herizon-desktop-builder:20261004-r1` Debian 13 image, with UI and test source mounted read-only, ran **7 passed in 1.45s** under manually started Xvfb with `QT_QPA_PLATFORM=xcb`. Pytest was installed only in that disposable, network-disabled QA container from its offline development cache. A prior `xvfb-run` launch waited for the X-server-ready signal; the task-owned container was stopped, and the manual Xvfb run passed. This verifies Qt/XCB widget and signal behavior; Xfce window-manager placement/compositor, installed-image autostart, root-controller integration, and VM boot remain untested here.
