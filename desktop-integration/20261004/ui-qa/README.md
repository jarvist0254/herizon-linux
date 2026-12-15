# Native Linux UI QA

- Screenshot: `desktop-bubble-ai-off.png` (1280×800 Xvfb root capture).
- Ran PySide6/XCB in a disposable network-isolated Linux container; current task-owned `li` source mounted read-only; real `CommandCenter` constructed with a new state directory.
- Controller status was AI off; the checkbox and visible state label matched. Model and head worker process handles were both `None` before and after capture.
- Visual inspection: panel and floating Hide bubble fit within the screen; header, AI toggle, close button, status, heads line, transcript placeholder, message field, and disabled Send control are legible and not clipped. The unused Xvfb desktop is black, as expected for this headless capture.
- No VM was touched.
