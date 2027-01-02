# Herizon Linux RC4 claim inventory

This page describes checks of RC4 version `1.2.4.1-rc.4` and package revision `1.2.4.1~rc.4-1`. The tested image is 6,799,360,000 bytes with SHA-256 `aa38e392bd07b30e7f56365ce215a6d00a14086a27872ec0b19a2bc66e0efb32`.

The [Audit Engineering RC3 investigation](https://www.audit.engineering/investigations/herizon-linux-rc3?lang=en) reports 51 claims. The individual statements, identifiers, dispositions and underlying evidence were unavailable for this inventory. The 23 groups below are our own and cannot be matched item by item to that list. The investigation assessed RC3 and does not endorse RC4.

The tests used an isolated RC4 filesystem and two offline virtual machines. These checks do not establish a release approval, publication status, physical installation or a working USB device. The isolated image suite reported 759 passing tests. A selected subset intended for the public source set reported 389 passes in a separate isolated image run. The recorded environments and limits are described in [TESTS.md](TESTS.md). A clean offline rebuild on the same build system reproduced all four Herizon packages and the build manifest byte for byte. Independent reproduction and an ISO rebuild were outside that check.

## Claim boundaries

| Topic | What the checks and documentation support |
| --- | --- |
| Local assistant | Local chat can work without internet or a cloud account when the local model and service are available. Network behavior of other applications is separate. |
| CPU resources | The local model path runs on CPU. Recorded guest checks used four virtual CPUs. A virtual CPU test cannot establish results on physical hardware. |
| Answer source | `/trace` can report the latest answer route and available labels or counters. Some details may be unavailable. The route display cannot show that every classifier ran or improved the reply. |
| Free-form answers | A completed local-model reply in the guest carried an unverified label. Older saved messages may lack the label. Important answers need checking. |
| Human review of actions | Supported document actions can require a preview and separate approval. A guest check covered editor approval and cancellation. Other isolated action exercises used test adapters. |
| Adaptive settings | The manual describes local resource policies for the performance profiles. Available CPUs, sensors and workload affect behavior. A general speed advantage has not been established. |
| Memory requirements | The fresh desktop guest used 8 GiB and a separate upgrade guest used 4 GiB. A universal minimum was not established. |
| USB capacity | The tested image size is given above. The 8 GB and 16 GB recommendations in earlier materials remain unverified on physical media. |
| App Pack counts | The component inventory lists ten packs, 1,529 cached Debian archives and three managed applications. Those units do not explain legacy totals of 200 and 226. |
| Offline App Packs | The guest completed simulations for ten packs and a graphical installation of the Science collection. Installation and removal for other selections depend on their inputs and need separate checks. |
| System privacy and telemetry | Local chat has a bounded offline path. Browsers, updates, optional Voice features and other applications may use a network. |
| Document access and search | Chat has separate grants for filename search and supported text reading in selected folders. Native search has its own scope. Bounded synthetic cases do not establish coverage of all formats, exhaustive secret detection or graphical search behavior. |
| Calendar weeks | Document task answers use the local date and a Monday-to-Sunday next week. Check the displayed range when interpreting relative dates. |
| Chat and web research | The documented local Chat path is distinct from the separate Voice application's optional online research. |
| Voice online research | Documentation describes an optional action that may send a selected query to an external service. The recorded checks did not exercise its consent or transmission. |
| Voice and audio | The guest availability view listed audio endpoints and stated that speech had not been tested. Working capture, recognition and playback require separate checks on the target device. |
| Languages | The English manual is the RC4 reference. Other-language guides and generated answers may be incomplete and need review by a fluent reader. |
| Matching source | RC3 revision 16 and RC4 revision 1 matched curated Herizon source snapshots. This local check cannot establish public link availability or complete corresponding source for every component in the ISO. |
| Reproducibility | The recorded offline rebuild reproduced four packages and the build manifest on the same build system. A third-party rebuild and ISO reproduction were outside its scope. |
| Updates and recovery | One virtual RC3 revision 16 desktop upgrade from a signed local repository preserved the tested home tree and existing SSH and firewall settings. Recovery used a fresh overlay of the unchanged original disk. Network delivery and automatic rollback were outside this test. |
| Conversation and action retention | A fresh guest showed completed conversation and completed action-record retention off. The update documentation describes retaining existing choices. Pending or uncertain records may remain for recovery, and changing a setting does not erase existing data. |
| Fresh-image network policy | The fresh guest showed an inbound drop policy with SSH and Cockpit disabled. The one upgraded guest retained its existing SSH and firewall settings. Effective network exposure and other roles need separate tests. |
| Generated answer quality | Free-form responses need human verification. Built-in answers and local-model responses use distinct routes. `/trace` reports the route when available. |

## Observed answer limitations

An offline synthetic science check captured ten local-model replies for review. One explanation of fish beneath ice incorrectly described ice keeping fish out of water. A lightning answer reversed the relative speeds of light and sound. A French explanation misrepresented day and night. These examples are individual observations and do not measure overall model accuracy. The recorded checks cover specific sessions and do not establish sustained workload behavior.
