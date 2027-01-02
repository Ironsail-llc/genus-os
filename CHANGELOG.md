## [1.166.6](https://github.com/Ironsail-llc/genus-os/compare/v1.166.5...v1.166.6) (2027-01-02)

### Bug Fixes

* **engine:** verify saved results and reuse action receipts (GEN-1474) ([#1161](https://github.com/Ironsail-llc/genus-os/issues/1161)) ([8edfe23](https://github.com/Ironsail-llc/genus-os/commit/8edfe23a5e0fef404eeeefa5d63a128daaa7a270))

## [1.166.5](https://github.com/Ironsail-llc/genus-os/compare/v1.166.4...v1.166.5) (2027-01-02)

### Performance Improvements

* **memory:** reuse line and clause scans for cited turns (GEN-1500) ([#1159](https://github.com/Ironsail-llc/genus-os/issues/1159)) ([87c868a](https://github.com/Ironsail-llc/genus-os/commit/87c868aa4ad7d45eb52b4cd319a3fb0639361af1))

## [1.166.4](https://github.com/Ironsail-llc/genus-os/compare/v1.166.3...v1.166.4) (2027-01-01)

### Bug Fixes

* **engine:** an interrupted event holds only itself, not every later event (GEN-1573) ([#1145](https://github.com/Ironsail-llc/genus-os/issues/1145)) ([dbaaedb](https://github.com/Ironsail-llc/genus-os/commit/dbaaedb3e8642387cfdb705562bd13b281b701b7)), closes [#1132](https://github.com/Ironsail-llc/genus-os/issues/1132)

## [1.166.3](https://github.com/Ironsail-llc/genus-os/compare/v1.166.2...v1.166.3) (2027-01-01)

### Bug Fixes

* **engine:** count planning and replanning usage (GEN-1471) ([f4ecb01](https://github.com/Ironsail-llc/genus-os/commit/f4ecb0196411f313ba7c9c373386d3fb90ff7889))

## [1.166.2](https://github.com/Ironsail-llc/genus-os/compare/v1.166.1...v1.166.2) (2027-01-01)

### Bug Fixes

* **memory:** keep search order after forgetting a turn (GEN-1472) ([1e866de](https://github.com/Ironsail-llc/genus-os/commit/1e866de0ab3a2b22ac03cf0765b62924328c1870))

## [1.166.1](https://github.com/Ironsail-llc/genus-os/compare/v1.166.0...v1.166.1) (2027-01-01)

### Bug Fixes

* **engine:** read skills by their displayed catalog names (GEN-1499) ([62f9617](https://github.com/Ironsail-llc/genus-os/commit/62f9617e9769968b4db5cef8e0138cffb453fba8))

## [1.166.0](https://github.com/Ironsail-llc/genus-os/compare/v1.165.2...v1.166.0) (2026-12-31)

### Features

* **helm:** a webhook receiver for a tenant cell (GEN-1582) ([#1136](https://github.com/Ironsail-llc/genus-os/issues/1136)) ([f2f9613](https://github.com/Ironsail-llc/genus-os/commit/f2f9613af1f07f19bec94ba6473edc9fcdd7823c))

## [1.165.2](https://github.com/Ironsail-llc/genus-os/compare/v1.165.1...v1.165.2) (2026-12-31)

### Bug Fixes

* **memory:** retire cited chat evidence with a fact (GEN-1472) ([0e56ad0](https://github.com/Ironsail-llc/genus-os/commit/0e56ad02dd71ef54c285744f501d96f1a5e64844))

## [1.165.1](https://github.com/Ironsail-llc/genus-os/compare/v1.165.0...v1.165.1) (2026-12-31)

### Bug Fixes

* **memory:** keep service and assistant evidence distinct (GEN-1500) ([229e5ff](https://github.com/Ironsail-llc/genus-os/commit/229e5fff91aa28b194a334ffa1f83a4d0113216d))

## [1.165.0](https://github.com/Ironsail-llc/genus-os/compare/v1.164.1...v1.165.0) (2026-12-31)

### Features

* **records:** a parent organization sees the records below it (GEN-1574) ([#1133](https://github.com/Ironsail-llc/genus-os/issues/1133)) ([f1848d4](https://github.com/Ironsail-llc/genus-os/commit/f1848d4361e85547c02d1174491b54205b8f5fda)), closes [#1134](https://github.com/Ironsail-llc/genus-os/issues/1134)

## [1.164.1](https://github.com/Ironsail-llc/genus-os/compare/v1.164.0...v1.164.1) (2026-12-31)

### Bug Fixes

* **engine:** an interrupted scheduled sweep no longer holds the next one (GEN-1573) ([#1132](https://github.com/Ironsail-llc/genus-os/issues/1132)) ([8829bfa](https://github.com/Ironsail-llc/genus-os/commit/8829bfa4512d316946c9518d32e2fe3e7e678189)), closes [#1124](https://github.com/Ironsail-llc/genus-os/issues/1124)
* **memory:** always label paired conflict sources and guide empty recall (GEN-1532) ([#1130](https://github.com/Ironsail-llc/genus-os/issues/1130)) ([eef8674](https://github.com/Ironsail-llc/genus-os/commit/eef867426eb7e1c5c6bbf454b786bcb29f3bcff8))
* **memory:** harden extraction prompt hygiene and strict openai_compat schemas (GEN-1500) ([#1131](https://github.com/Ironsail-llc/genus-os/issues/1131)) ([041b278](https://github.com/Ironsail-llc/genus-os/commit/041b27873240f7fe8e3adef55d9b7c64f63a809b))

### Tests

* **engine:** verify recovery with and without planning (GEN-1250) ([45e1791](https://github.com/Ironsail-llc/genus-os/commit/45e179119560d009444c9c7b1832aa7d8a80e9f0))

## [1.164.0](https://github.com/Ironsail-llc/genus-os/compare/v1.163.8...v1.164.0) (2026-12-31)

### Features

* **app:** one app in five places, with chat beside the canvas (GEN-1564) ([#1114](https://github.com/Ironsail-llc/genus-os/issues/1114)) ([db18af0](https://github.com/Ironsail-llc/genus-os/commit/db18af0a31921af710f917d9c4b49302ac95dc56)), closes [#1120](https://github.com/Ironsail-llc/genus-os/issues/1120) [#1120](https://github.com/Ironsail-llc/genus-os/issues/1120) [#1121](https://github.com/Ironsail-llc/genus-os/issues/1121)

## [1.163.8](https://github.com/Ironsail-llc/genus-os/compare/v1.163.7...v1.163.8) (2026-12-31)

### Bug Fixes

* **engine:** match skill instructions to available tools (GEN-1499) ([ae2f711](https://github.com/Ironsail-llc/genus-os/commit/ae2f711b0e5595b2a07ae257439f5c64ce2ba764))

## [1.163.7](https://github.com/Ironsail-llc/genus-os/compare/v1.163.6...v1.163.7) (2026-12-31)

### Bug Fixes

* **engine:** record direct writes in scheduled workflows (GEN-1250) ([04dfd6d](https://github.com/Ironsail-llc/genus-os/commit/04dfd6d50807783563716ace8376b7e0ad917688))

## [1.163.6](https://github.com/Ironsail-llc/genus-os/compare/v1.163.5...v1.163.6) (2026-12-31)

### Bug Fixes

* **engine:** protect saved workflow run details (GEN-1250) ([fdada27](https://github.com/Ironsail-llc/genus-os/commit/fdada27833a427568c422e5f74e7be839fcb9b8c))

## [1.163.5](https://github.com/Ironsail-llc/genus-os/compare/v1.163.4...v1.163.5) (2026-12-31)

### Bug Fixes

* **memory:** surface a linked correction on an old match (GEN-1532) ([7479e38](https://github.com/Ironsail-llc/genus-os/commit/7479e38b5dff20050064f166c4dd0de7b2c9e1f2))

## [1.163.4](https://github.com/Ironsail-llc/genus-os/compare/v1.163.3...v1.163.4) (2026-12-31)

### Bug Fixes

* **engine:** keep approval waits and claim each once (GEN-1250) ([dfe1ba6](https://github.com/Ironsail-llc/genus-os/commit/dfe1ba640b5e5aee784e2930949a8c140fa9ee2a))
* **memory:** keep cited preferences current (GEN-1472) ([66dead7](https://github.com/Ironsail-llc/genus-os/commit/66dead71d73f49c255a2cc3b147f35bdfde70bed))

## [1.163.3](https://github.com/Ironsail-llc/genus-os/compare/v1.163.2...v1.163.3) (2026-12-30)

### Bug Fixes

* **memory:** read chat turns after ordered saves (GEN-1501) ([44ed0cb](https://github.com/Ironsail-llc/genus-os/commit/44ed0cbac010a14a2f83c2813cc1d2be72c0d166))

## [1.163.2](https://github.com/Ironsail-llc/genus-os/compare/v1.163.1...v1.163.2) (2026-12-30)

### Bug Fixes

* **memory:** protect edits and withdraw stale recall (GEN-1472) ([721ac36](https://github.com/Ironsail-llc/genus-os/commit/721ac36aa0eff25bff9db8883dfc96a6eb9a9c3b))

## [1.163.1](https://github.com/Ironsail-llc/genus-os/compare/v1.163.0...v1.163.1) (2026-12-30)

### Bug Fixes

* **core:** guard corrected facts and queued starts (GEN-1469) ([12f6354](https://github.com/Ironsail-llc/genus-os/commit/12f6354f85d8c58bb42fa6fa46d373a8762d9da9))

## [1.163.0](https://github.com/Ironsail-llc/genus-os/compare/v1.162.1...v1.163.0) (2026-12-30)

### Features

* **core:** check saved guidance and retry summaries (GEN-1469) ([6890670](https://github.com/Ironsail-llc/genus-os/commit/689067015aaade1a74f6de4ae4182a50e76b7144))

## [1.162.1](https://github.com/Ironsail-llc/genus-os/compare/v1.162.0...v1.162.1) (2026-12-30)

### Bug Fixes

* **core:** preserve edits across reads and summaries (GEN-1469) ([7afdff2](https://github.com/Ironsail-llc/genus-os/commit/7afdff28847a385edb300299123e246f3346cfc5))

## [1.162.0](https://github.com/Ironsail-llc/genus-os/compare/v1.161.5...v1.162.0) (2026-12-30)

### Features

* **knowledge:** add versioned shared staff references (GEN-1499) ([92cfeb9](https://github.com/Ironsail-llc/genus-os/commit/92cfeb9b5f2a236b79e1d31f4db6b8f6cf3a2ee0))

## [1.161.5](https://github.com/Ironsail-llc/genus-os/compare/v1.161.4...v1.161.5) (2026-12-30)

### Bug Fixes

* **core:** preserve memory sources and staff edits (GEN-1469) ([7365bf3](https://github.com/Ironsail-llc/genus-os/commit/7365bf3be32c94922caa742b2cd060f94d604ca7))

## [1.161.4](https://github.com/Ironsail-llc/genus-os/compare/v1.161.3...v1.161.4) (2026-12-30)

### Bug Fixes

* **crm:** verify live editor assignments across teaching and memory routes (GEN-1526) ([#1097](https://github.com/Ironsail-llc/genus-os/issues/1097)) ([ea68b62](https://github.com/Ironsail-llc/genus-os/commit/ea68b623b7cbfc88f0430edf904349582f9df3f4))

## [1.161.3](https://github.com/Ironsail-llc/genus-os/compare/v1.161.2...v1.161.3) (2026-12-30)

### Bug Fixes

* **memory:** keep facts when a summary is cut short (GEN-1559) ([#1096](https://github.com/Ironsail-llc/genus-os/issues/1096)) ([59426da](https://github.com/Ironsail-llc/genus-os/commit/59426da138437d738e9a0e6d3f6034a7e5a92aef))

## [1.161.2](https://github.com/Ironsail-llc/genus-os/compare/v1.161.1...v1.161.2) (2026-12-29)

### Performance Improvements

* **engine:** compact repeated memory fields without loss (GEN-1473) ([#1075](https://github.com/Ironsail-llc/genus-os/issues/1075)) ([3bfb83f](https://github.com/Ironsail-llc/genus-os/commit/3bfb83fbe8dabeaa7c674994708959ef011a48e2))

## [1.161.1](https://github.com/Ironsail-llc/genus-os/compare/v1.161.0...v1.161.1) (2026-12-28)

### Bug Fixes

* **core:** batch mail-tenant, staff-draft, and fresh-read fixes (GEN-1469) ([#1095](https://github.com/Ironsail-llc/genus-os/issues/1095)) ([28c2978](https://github.com/Ironsail-llc/genus-os/commit/28c2978fb62b19d691987a59795f7f872866661f)), closes [#1091](https://github.com/Ironsail-llc/genus-os/issues/1091) [#1092](https://github.com/Ironsail-llc/genus-os/issues/1092) [#1093](https://github.com/Ironsail-llc/genus-os/issues/1093) [#1094](https://github.com/Ironsail-llc/genus-os/issues/1094)

## [1.161.0](https://github.com/Ironsail-llc/genus-os/compare/v1.160.0...v1.161.0) (2026-12-27)

### Features

* **app:** batch staff knowledge, skills, RLS and CAS (GEN-1469) ([#1090](https://github.com/Ironsail-llc/genus-os/issues/1090)) ([087c708](https://github.com/Ironsail-llc/genus-os/commit/087c708e435c9e2682d4acc2e3fce85fd213137b)), closes [#1085](https://github.com/Ironsail-llc/genus-os/issues/1085) [#1086](https://github.com/Ironsail-llc/genus-os/issues/1086) [#1087](https://github.com/Ironsail-llc/genus-os/issues/1087) [#1088](https://github.com/Ironsail-llc/genus-os/issues/1088) [#1089](https://github.com/Ironsail-llc/genus-os/issues/1089)

## [1.160.0](https://github.com/Ironsail-llc/genus-os/compare/v1.159.0...v1.160.0) (2026-12-27)

### Features

* **memory:** review frozen evaluation evidence offline (GEN-1470) ([#1070](https://github.com/Ironsail-llc/genus-os/issues/1070)) ([88739cb](https://github.com/Ironsail-llc/genus-os/commit/88739cb4b8a854e6d439b07850250c7c0db46c09))

### Bug Fixes

* **engine:** batch tenant scope, tie-break and cache fixes (GEN-1469) ([#1084](https://github.com/Ironsail-llc/genus-os/issues/1084)) ([7c987fe](https://github.com/Ironsail-llc/genus-os/commit/7c987fe53961d3be9e97023346c0dfc673c11518)), closes [#1081](https://github.com/Ironsail-llc/genus-os/issues/1081) [#1083](https://github.com/Ironsail-llc/genus-os/issues/1083) [#1080](https://github.com/Ironsail-llc/genus-os/issues/1080)
* **rls:** enforce RLS on chat_messages and channel map (GEN-1485) ([#1082](https://github.com/Ironsail-llc/genus-os/issues/1082)) ([a969f26](https://github.com/Ironsail-llc/genus-os/commit/a969f26d42764d721c4ebc07439dbeb54593f155))

### Performance Improvements

* **llm:** cache and coalesce repeated query embeddings (GEN-1484) ([#1071](https://github.com/Ironsail-llc/genus-os/issues/1071)) ([067b648](https://github.com/Ironsail-llc/genus-os/commit/067b648cdc9cac6d75c416bf8b200680dea99fc3))

### Tests

* **memory:** fix the UTC clock for drift evidence (GEN-1472) ([#1079](https://github.com/Ironsail-llc/genus-os/issues/1079)) ([e401a05](https://github.com/Ironsail-llc/genus-os/commit/e401a056557efb89d1bf81ecdc66a375efef832b))

## [1.159.0](https://github.com/Ironsail-llc/genus-os/compare/v1.158.1...v1.159.0) (2026-12-26)

### Features

* **memory:** support reasoning_effort and trust clause fixes (GEN-1483) ([#1069](https://github.com/Ironsail-llc/genus-os/issues/1069)) ([c298bb0](https://github.com/Ironsail-llc/genus-os/commit/c298bb0a68ba0e020dec684c3bc8395bd373f22c))

## [1.158.1](https://github.com/Ironsail-llc/genus-os/compare/v1.158.0...v1.158.1) (2026-12-26)

### Bug Fixes

* **engine:** keep endpoint prompt prefix deterministic (GEN-1471) ([#1068](https://github.com/Ironsail-llc/genus-os/issues/1068)) ([cb21faf](https://github.com/Ironsail-llc/genus-os/commit/cb21fafb29a420f122511cb4177a9529bc269643))

## [1.158.0](https://github.com/Ironsail-llc/genus-os/compare/v1.157.1...v1.158.0) (2026-12-24)

### Features

* **a2a:** multi-tenant handoffs, PHI gate hardening, platform-triage template, and legacy messaging cleanup (GEN-1445) ([#1062](https://github.com/Ironsail-llc/genus-os/issues/1062)) ([7c3ac8c](https://github.com/Ironsail-llc/genus-os/commit/7c3ac8c81628427c9679a9ea7cdefb01aa5b8617)), closes [#1061](https://github.com/Ironsail-llc/genus-os/issues/1061) [#1061](https://github.com/Ironsail-llc/genus-os/issues/1061)

## [1.157.1](https://github.com/Ironsail-llc/genus-os/compare/v1.157.0...v1.157.1) (2026-12-24)

### Bug Fixes

* **engine:** size short_answer_kwargs for thinking endpoints (GEN-1457) ([#1065](https://github.com/Ironsail-llc/genus-os/issues/1065)) ([98a5b65](https://github.com/Ironsail-llc/genus-os/commit/98a5b659abffc5490f69dbc08ec94047eac88d57))

## [1.157.0](https://github.com/Ironsail-llc/genus-os/compare/v1.156.2...v1.157.0) (2026-12-24)

### Features

* **a2a:** implement a2a v1.0 protocol, server, and tools (GEN-1444) ([#1061](https://github.com/Ironsail-llc/genus-os/issues/1061)) ([d476659](https://github.com/Ironsail-llc/genus-os/commit/d4766593523b99e10b73a8e16e43004ff64f4ebf))

## [1.156.2](https://github.com/Ironsail-llc/genus-os/compare/v1.156.1...v1.156.2) (2026-12-24)

### Bug Fixes

* **engine:** benchmark runs leave no guardrail rows, hooks or autodream (GEN-1441) ([#1063](https://github.com/Ironsail-llc/genus-os/issues/1063)) ([bf6e0c0](https://github.com/Ironsail-llc/genus-os/commit/bf6e0c05b105cd34712edbb3e9a163611f0ca45f))

## [1.156.1](https://github.com/Ironsail-llc/genus-os/compare/v1.156.0...v1.156.1) (2026-12-24)

### Bug Fixes

* **engine:** isolate teams and correlate cross-cell calls (GEN-1443) ([#1060](https://github.com/Ironsail-llc/genus-os/issues/1060)) ([eb2ecda](https://github.com/Ironsail-llc/genus-os/commit/eb2ecda408af95aa12247c8d4cdd43a29c0040f5))

## [1.156.0](https://github.com/Ironsail-llc/genus-os/compare/v1.155.3...v1.156.0) (2026-12-23)

### Features

* **engine:** correct agents and change workflows while Genus runs (GEN-1412) ([#1058](https://github.com/Ironsail-llc/genus-os/issues/1058)) ([3e6a9d9](https://github.com/Ironsail-llc/genus-os/commit/3e6a9d9f0b532436ef1706b71cc7da527f2778fc)), closes [#1040](https://github.com/Ironsail-llc/genus-os/issues/1040) [#1054](https://github.com/Ironsail-llc/genus-os/issues/1054) [#1055](https://github.com/Ironsail-llc/genus-os/issues/1055) [#1057](https://github.com/Ironsail-llc/genus-os/issues/1057) [#1050](https://github.com/Ironsail-llc/genus-os/issues/1050) [#1056](https://github.com/Ironsail-llc/genus-os/issues/1056) [#1048](https://github.com/Ironsail-llc/genus-os/issues/1048) [#1053](https://github.com/Ironsail-llc/genus-os/issues/1053) [#1054](https://github.com/Ironsail-llc/genus-os/issues/1054) [#1055](https://github.com/Ironsail-llc/genus-os/issues/1055) [#1056](https://github.com/Ironsail-llc/genus-os/issues/1056) [#1053](https://github.com/Ironsail-llc/genus-os/issues/1053)

### Bug Fixes

* **docker:** delete the flawed Pillow module from the image (GEN-1408) ([#1059](https://github.com/Ironsail-llc/genus-os/issues/1059)) ([e2b0bdd](https://github.com/Ironsail-llc/genus-os/commit/e2b0bdd619935be4be3e4d04c954bfe04a1a3f71))

## [1.155.3](https://github.com/Ironsail-llc/genus-os/compare/v1.155.2...v1.155.3) (2026-12-23)

### Bug Fixes

* **deps:** upgrade every dependency with a known fixed vulnerability (GEN-1424) ([#1049](https://github.com/Ironsail-llc/genus-os/issues/1049)) ([4e074d0](https://github.com/Ironsail-llc/genus-os/commit/4e074d011bd8d753612c8e7b5e05ddb131824c2a)), closes [#678](https://github.com/Ironsail-llc/genus-os/issues/678) [#870](https://github.com/Ironsail-llc/genus-os/issues/870) [#1043](https://github.com/Ironsail-llc/genus-os/issues/1043)
* **engine:** engine tools use the configured model, not a hardcoded one (GEN-1401) ([#1041](https://github.com/Ironsail-llc/genus-os/issues/1041)) ([dfb85d5](https://github.com/Ironsail-llc/genus-os/commit/dfb85d5560ffe53f3a4d97a9f9f6420543f743bf))
* **engine:** stop shipping orjson, raise pypdf to 7.2.0 (GEN-1408) ([#1045](https://github.com/Ironsail-llc/genus-os/issues/1045)) ([2448007](https://github.com/Ironsail-llc/genus-os/commit/2448007ad2b140fd1a7f1d5fed9de58adf1bd28e))

### Tests

* **engine:** do not time the model client's first import in the PDF test (GEN-1401) ([#1046](https://github.com/Ironsail-llc/genus-os/issues/1046)) ([970b727](https://github.com/Ironsail-llc/genus-os/commit/970b7277b09fec30845e3bc08657058d164b61e8))

## [1.155.2](https://github.com/Ironsail-llc/genus-os/compare/v1.155.1...v1.155.2) (2026-12-22)

### Bug Fixes

* **engine:** run opus jobs on Claude Opus 5.6 (GEN-1404) ([#1042](https://github.com/Ironsail-llc/genus-os/issues/1042)) ([bcb010e](https://github.com/Ironsail-llc/genus-os/commit/bcb010eb7738c5c51f026aecfc7ce7e6224bfee5)), closes [#1039](https://github.com/Ironsail-llc/genus-os/issues/1039)

### Documentation

* **claude:** cut the agent instruction files to what the code cannot show (GEN-1360) ([#1034](https://github.com/Ironsail-llc/genus-os/issues/1034)) ([330d7b3](https://github.com/Ironsail-llc/genus-os/commit/330d7b395d09ff44f26740a5586e995ad3a863a7))

## [1.155.1](https://github.com/Ironsail-llc/genus-os/compare/v1.155.0...v1.155.1) (2026-12-18)

### Bug Fixes

* **ci:** pull Docker Hub images through our ECR cache (ADR 0005) ([#1032](https://github.com/Ironsail-llc/genus-os/issues/1032)) ([46480c4](https://github.com/Ironsail-llc/genus-os/commit/46480c4240f905e986c94aace24f1d9c52ba6606))
* **security:** daily OS patch layer in both images (Node Dec-2026 / container vulns) ([#1037](https://github.com/Ironsail-llc/genus-os/issues/1037)) ([1f4b771](https://github.com/Ironsail-llc/genus-os/commit/1f4b771b99b1f34036ad3d95178ddd98189dfa04))

## [1.155.0](https://github.com/Ironsail-llc/genus-os/compare/v1.154.0...v1.155.0) (2026-12-16)

### Features

* **engine:** crm tools take a unique short record id (GEN-1321) ([#1029](https://github.com/Ironsail-llc/genus-os/issues/1029)) ([e5990c7](https://github.com/Ironsail-llc/genus-os/commit/e5990c717f11be5727133f8ef8046b45f838124c))

### Bug Fixes

* **engine:** an unknown write no longer holds a task for a person (GEN-1330) ([#1030](https://github.com/Ironsail-llc/genus-os/issues/1030)) ([6441ed6](https://github.com/Ironsail-llc/genus-os/commit/6441ed69a3b9b7b39be38dacb2f5f57195b6ee29)), closes [#1031](https://github.com/Ironsail-llc/genus-os/issues/1031)

## [1.154.0](https://github.com/Ironsail-llc/genus-os/compare/v1.153.1...v1.154.0) (2026-12-16)

### Features

* **engine:** per-model request defaults on an inference endpoint (GEN-1318) ([#1027](https://github.com/Ironsail-llc/genus-os/issues/1027)) ([f60c5a4](https://github.com/Ironsail-llc/genus-os/commit/f60c5a4c2171146a003bf08540c127cea69e2591))

## [1.153.1](https://github.com/Ironsail-llc/genus-os/compare/v1.153.0...v1.153.1) (2026-12-16)

### Bug Fixes

* **engine:** settle a create that certainly failed as not applied (GEN-1319) ([#1028](https://github.com/Ironsail-llc/genus-os/issues/1028)) ([2df13ad](https://github.com/Ironsail-llc/genus-os/commit/2df13ad7359fda9c851b15fd9f0fef2c4c7b028d))

## [1.153.0](https://github.com/Ironsail-llc/genus-os/compare/v1.152.0...v1.153.0) (2026-12-15)

### Features

* **crm:** update_task adds or removes tags and keeps engine-owned ones (GEN-1283) ([#1018](https://github.com/Ironsail-llc/genus-os/issues/1018)) ([ad62e0a](https://github.com/Ironsail-llc/genus-os/commit/ad62e0afb0142660b1e2f20702687ec7b494b9aa))
* **engine:** agent shadow mode for outward tool calls (GEN-1246) ([#1005](https://github.com/Ironsail-llc/genus-os/issues/1005)) ([5e2e240](https://github.com/Ironsail-llc/genus-os/commit/5e2e240cd6353be20df18d1d6dcfdb2edbe37f3a))

### Bug Fixes

* **crm:** resolve a contact by the email on its own record ([#1000](https://github.com/Ironsail-llc/genus-os/issues/1000)) ([333cad0](https://github.com/Ironsail-llc/genus-os/commit/333cad0d9d69462ad56b026bd93c676922d5e79d))

## [1.152.0](https://github.com/Ironsail-llc/genus-os/compare/v1.151.0...v1.152.0) (2026-12-14)

### Features

* **crm:** a task reaching its follow-up time emits one task.due event (GEN-1252) ([#1006](https://github.com/Ironsail-llc/genus-os/issues/1006)) ([ff0ea29](https://github.com/Ironsail-llc/genus-os/commit/ff0ea2922d3af99365c0f70331438beb3bb9b6a4))
* **crm:** idempotent conversations and identifier-only contacts (GEN-1248) ([#1007](https://github.com/Ironsail-llc/genus-os/issues/1007)) ([5cc49de](https://github.com/Ironsail-llc/genus-os/commit/5cc49dee6f38b93752af97fe02ca13acace4f39b))
* **engine:** a per-agent skills list in the manifest (GEN-1215) ([#1003](https://github.com/Ironsail-llc/genus-os/issues/1003)) ([784844f](https://github.com/Ironsail-llc/genus-os/commit/784844f8d4cb063820d7290b4c6bdd3525cd0a1b))
* **engine:** agent step JSON answer readable by later steps (GEN-1249) ([#1011](https://github.com/Ironsail-llc/genus-os/issues/1011)) ([38b9760](https://github.com/Ironsail-llc/genus-os/commit/38b9760e6d1217c668d805473572df3764ebfa49))
* **engine:** hook payload match, task assignment runs agent, escalate_case (GEN-1251) ([#1008](https://github.com/Ironsail-llc/genus-os/issues/1008)) ([1a68a82](https://github.com/Ironsail-llc/genus-os/commit/1a68a821ddaedb56e34b67ae4ad62696a879320e))
* **engine:** registry rows for gpt-6.2-astra and the gemini 4 models (GEN-1275) ([#1009](https://github.com/Ironsail-llc/genus-os/issues/1009)) ([47ac6e4](https://github.com/Ironsail-llc/genus-os/commit/47ac6e4b0ecc7c1251758d5f2545bfa04df07de9))
* **engine:** workflow concurrency key and no silent skip for a busy agent step (GEN-1214) ([#1004](https://github.com/Ironsail-llc/genus-os/issues/1004)) ([e0f0f55](https://github.com/Ironsail-llc/genus-os/commit/e0f0f554529e6cfe00327ac01dd6ce58e9ab1c7a))

### Bug Fixes

* **deps:** update dashboard dependencies for newly published advisories (GEN-1279) ([#1015](https://github.com/Ironsail-llc/genus-os/issues/1015)) ([924837e](https://github.com/Ironsail-llc/genus-os/commit/924837e2fd08756dfdf966132376250843dd865a))
* **engine:** a completed run leaves open a task the agent kept open (GEN-1287) ([#1020](https://github.com/Ironsail-llc/genus-os/issues/1020)) ([6e0730c](https://github.com/Ironsail-llc/genus-os/commit/6e0730c4d19f8663a66b62fbda79e2f721818ba8))
* **engine:** a run's outcome merges into its task's tags instead of replacing them (GEN-1281) ([#1017](https://github.com/Ironsail-llc/genus-os/issues/1017)) ([fdd3e0f](https://github.com/Ironsail-llc/genus-os/commit/fdd3e0f4abc16efc354cd0463a8ecd873f274f50))
* **engine:** an unknown write no longer blocks the agent from reporting it (GEN-1298) ([#1021](https://github.com/Ironsail-llc/genus-os/issues/1021)) ([49220bf](https://github.com/Ironsail-llc/genus-os/commit/49220bf24abbccd4b9b39e8e23c1a9f64b44b2e3)), closes [#1008](https://github.com/Ironsail-llc/genus-os/issues/1008) [#1008](https://github.com/Ironsail-llc/genus-os/issues/1008)
* **engine:** spawning and read-only tools are never fenced as effects (GEN-1250) ([#1024](https://github.com/Ironsail-llc/genus-os/issues/1024)) ([426e0b5](https://github.com/Ironsail-llc/genus-os/commit/426e0b52d94625ed50ec095f95b8ae78b75f60dd))

### Tests

* **app:** wait for room outbox attach before typing in room-load test (GEN-1282) ([#1025](https://github.com/Ironsail-llc/genus-os/issues/1025)) ([b7c57e7](https://github.com/Ironsail-llc/genus-os/commit/b7c57e7af21d58caf06b31c9c82ceaf6a4c4c309))

## [1.151.0](https://github.com/Ironsail-llc/genus-os/compare/v1.150.0...v1.151.0) (2026-12-11)

### Features

* **pr-review:** post medium findings as non-blocking comments (GEN-1210) ([#1001](https://github.com/Ironsail-llc/genus-os/issues/1001)) ([e7dea37](https://github.com/Ironsail-llc/genus-os/commit/e7dea377cc9c706f8cc05153929e9e28962cb0c7))

## [1.150.0](https://github.com/Ironsail-llc/genus-os/compare/v1.149.0...v1.150.0) (2026-12-06)

### Features

* **goals:** unbounded goals, usd-only budgets & actionable alerts (GEN-1171) ([#997](https://github.com/Ironsail-llc/genus-os/issues/997)) ([1c867db](https://github.com/Ironsail-llc/genus-os/commit/1c867dba6109535429d4f2e6472dac5549a2cce6))

## [1.149.0](https://github.com/Ironsail-llc/genus-os/compare/v1.148.2...v1.149.0) (2026-12-06)

### Features

* **inference:** self-hosted token kit & observability (GEN-1169) ([#996](https://github.com/Ironsail-llc/genus-os/issues/996)) ([d2bfa2d](https://github.com/Ironsail-llc/genus-os/commit/d2bfa2d7b4f4701721f91aa59d161cd68fc33767))
* **inference:** unified multi-protocol inference plane (GEN-1161) ([#995](https://github.com/Ironsail-llc/genus-os/issues/995)) ([399d772](https://github.com/Ironsail-llc/genus-os/commit/399d7728ef0a7ebfe20dbdc6f469ab9225c7ddd4)), closes [#990](https://github.com/Ironsail-llc/genus-os/issues/990) [#991](https://github.com/Ironsail-llc/genus-os/issues/991) [#992](https://github.com/Ironsail-llc/genus-os/issues/992) [#993](https://github.com/Ironsail-llc/genus-os/issues/993) [#994](https://github.com/Ironsail-llc/genus-os/issues/994)

## [1.148.2](https://github.com/Ironsail-llc/genus-os/compare/v1.148.1...v1.148.2) (2026-12-04)

### Bug Fixes

* **engine:** schema alerts, own-tenant writes, review quota (GEN-1118) ([#985](https://github.com/Ironsail-llc/genus-os/issues/985)) ([9a97576](https://github.com/Ironsail-llc/genus-os/commit/9a97576e17742673facab9672c08a9f8df4693f9)), closes [#986](https://github.com/Ironsail-llc/genus-os/issues/986) [#981](https://github.com/Ironsail-llc/genus-os/issues/981) [#982](https://github.com/Ironsail-llc/genus-os/issues/982)

## [1.148.1](https://github.com/Ironsail-llc/genus-os/compare/v1.148.0...v1.148.1) (2026-12-03)

### Bug Fixes

* **pr-review:** follow asked pull requests; failed reviews clean up and alert (GEN-1125) ([#984](https://github.com/Ironsail-llc/genus-os/issues/984)) ([16ec758](https://github.com/Ironsail-llc/genus-os/commit/16ec75861175c9f38449eb2f93d8939456685792))

## [1.148.0](https://github.com/Ironsail-llc/genus-os/compare/v1.147.0...v1.148.0) (2026-12-03)

### Features

* **engine:** crm affiliations, org-wide pr review and fixes (GEN-1116) ([#980](https://github.com/Ironsail-llc/genus-os/issues/980)) ([15cd864](https://github.com/Ironsail-llc/genus-os/commit/15cd86450aa94807a36d76922608659dd8466f7a)), closes [#674](https://github.com/Ironsail-llc/genus-os/issues/674) [#697](https://github.com/Ironsail-llc/genus-os/issues/697) [#724](https://github.com/Ironsail-llc/genus-os/issues/724) [#725](https://github.com/Ironsail-llc/genus-os/issues/725) [#780](https://github.com/Ironsail-llc/genus-os/issues/780) [#858](https://github.com/Ironsail-llc/genus-os/issues/858) [#864](https://github.com/Ironsail-llc/genus-os/issues/864) [#865](https://github.com/Ironsail-llc/genus-os/issues/865) [#878](https://github.com/Ironsail-llc/genus-os/issues/878) [#884](https://github.com/Ironsail-llc/genus-os/issues/884) [#890](https://github.com/Ironsail-llc/genus-os/issues/890) [#908](https://github.com/Ironsail-llc/genus-os/issues/908) [#909](https://github.com/Ironsail-llc/genus-os/issues/909) [#954](https://github.com/Ironsail-llc/genus-os/issues/954) [#955](https://github.com/Ironsail-llc/genus-os/issues/955) [#964](https://github.com/Ironsail-llc/genus-os/issues/964) [#968](https://github.com/Ironsail-llc/genus-os/issues/968) [#969](https://github.com/Ironsail-llc/genus-os/issues/969) [#970](https://github.com/Ironsail-llc/genus-os/issues/970)

## [1.147.0](https://github.com/Ironsail-llc/genus-os/compare/v1.146.0...v1.147.0) (2026-12-02)

### Features

* **memory:** memory and knowledge graph system (GEN-859) ([#959](https://github.com/Ironsail-llc/genus-os/issues/959)) ([d41941d](https://github.com/Ironsail-llc/genus-os/commit/d41941d1e2530b260d3aa29611dbbf1ae346974d))

## [1.146.0](https://github.com/Ironsail-llc/genus-os/compare/v1.145.0...v1.146.0) (2026-12-02)

### Features

* **tools:** add read-only github_search_code and github_read_file tools (GEN-1083) ([#971](https://github.com/Ironsail-llc/genus-os/issues/971)) ([fbdfc48](https://github.com/Ironsail-llc/genus-os/commit/fbdfc48e15d684e464ecc564ad419e208e0cfdbc))

## [1.145.0](https://github.com/Ironsail-llc/genus-os/compare/v1.144.1...v1.145.0) (2026-12-01)

### Features

* **engine:** add uniform fleet circuit breakers (GEN-1028) ([#962](https://github.com/Ironsail-llc/genus-os/issues/962)) ([d64fd4f](https://github.com/Ironsail-llc/genus-os/commit/d64fd4ff6b5aa3da35fc54a3e5209d43c5f395fb))

### Performance Improvements

* **engine:** freeze startup GC objects and reset bench warmup (GEN-1072) ([#967](https://github.com/Ironsail-llc/genus-os/issues/967)) ([6a37032](https://github.com/Ironsail-llc/genus-os/commit/6a3703290d594344c6fdb2e8770576b17ac44e06))

## [1.144.1](https://github.com/Ironsail-llc/genus-os/compare/v1.144.0...v1.144.1) (2026-12-01)

### Bug Fixes

* **coding:** bundle codex-package and collapse bwrap paths (GEN-1063) ([#963](https://github.com/Ironsail-llc/genus-os/issues/963)) ([e7a826a](https://github.com/Ironsail-llc/genus-os/commit/e7a826ad8a0fab4bb7fcc4b069ce9116cf50a0d7))

## [1.144.0](https://github.com/Ironsail-llc/genus-os/compare/v1.143.0...v1.144.0) (2026-12-01)

### Features

* **coding:** add Codex CLI backend for coding and review jobs (GEN-1063) ([#961](https://github.com/Ironsail-llc/genus-os/issues/961)) ([d64ef34](https://github.com/Ironsail-llc/genus-os/commit/d64ef348cd08e5bf865b8e846365b8e6c8adf256))

## [1.143.0](https://github.com/Ironsail-llc/genus-os/compare/v1.142.0...v1.143.0) (2026-12-01)

### Features

* **engine:** add tiers, litellm memory, and llm steps (GEN-1027) ([#960](https://github.com/Ironsail-llc/genus-os/issues/960)) ([c67b32f](https://github.com/Ironsail-llc/genus-os/commit/c67b32ffc912d9096e26f2f06bd0b3b18f3960bb))

## [1.142.0](https://github.com/Ironsail-llc/genus-os/compare/v1.141.0...v1.142.0) (2026-11-30)

### Features

* **engine:** optimize prompts, json parsing, guardrails, and breakers (GEN-1022) ([#957](https://github.com/Ironsail-llc/genus-os/issues/957)) ([ff46d16](https://github.com/Ironsail-llc/genus-os/commit/ff46d164bf1ea95ed0893080a76a8b818390cddf))

## [1.141.0](https://github.com/Ironsail-llc/genus-os/compare/v1.140.0...v1.141.0) (2026-11-28)

### Features

* **engine:** let a parent tenant's agent run a child's tools (GEN-925) ([#949](https://github.com/Ironsail-llc/genus-os/issues/949)) ([28a4321](https://github.com/Ironsail-llc/genus-os/commit/28a4321d02c84dbb29d5f3ff57435ecc329c3a89))

## [1.140.0](https://github.com/Ironsail-llc/genus-os/compare/v1.139.0...v1.140.0) (2026-11-26)

### Features

* **engine:** deliver datadog findings and alerts per tenant (GEN-899) ([#943](https://github.com/Ironsail-llc/genus-os/issues/943)) ([6ad5dae](https://github.com/Ironsail-llc/genus-os/commit/6ad5daea3567eeb64034ea6d39ba7687b0d86d4b))

## [1.139.0](https://github.com/Ironsail-llc/genus-os/compare/v1.138.3...v1.139.0) (2026-11-26)

### Features

* **engine:** datadog tools, logs page, watch and alert intake (GEN-888) ([#939](https://github.com/Ironsail-llc/genus-os/issues/939)) ([0767519](https://github.com/Ironsail-llc/genus-os/commit/07675190fc7dcac48dc62ef3562ed8e49bebecf0)), closes [#932](https://github.com/Ironsail-llc/genus-os/issues/932) [#930](https://github.com/Ironsail-llc/genus-os/issues/930) [#934](https://github.com/Ironsail-llc/genus-os/issues/934) [#931](https://github.com/Ironsail-llc/genus-os/issues/931) [#935](https://github.com/Ironsail-llc/genus-os/issues/935) [#928](https://github.com/Ironsail-llc/genus-os/issues/928) [#927](https://github.com/Ironsail-llc/genus-os/issues/927) [#933](https://github.com/Ironsail-llc/genus-os/issues/933) [#929](https://github.com/Ironsail-llc/genus-os/issues/929) [#926](https://github.com/Ironsail-llc/genus-os/issues/926)
* **engine:** read datadog per tenant behind a scope filter (GEN-889) ([#926](https://github.com/Ironsail-llc/genus-os/issues/926)) ([79dca75](https://github.com/Ironsail-llc/genus-os/commit/79dca753d03d41cfd724d27750d5ceacd628496a))

## [1.138.3](https://github.com/Ironsail-llc/genus-os/compare/v1.138.2...v1.138.3) (2026-11-23)

### Bug Fixes

* **engine:** name each block's props in the publish tool (GEN-858) ([#907](https://github.com/Ironsail-llc/genus-os/issues/907)) ([080aea4](https://github.com/Ironsail-llc/genus-os/commit/080aea43dd251344ae3d6ef2b68ae41ceef3b6cd))

## [1.138.2](https://github.com/Ironsail-llc/genus-os/compare/v1.138.1...v1.138.2) (2026-11-22)

### Bug Fixes

* **engine:** hand a workspace run its publish tool (GEN-857) ([#906](https://github.com/Ironsail-llc/genus-os/issues/906)) ([0720f64](https://github.com/Ironsail-llc/genus-os/commit/0720f6449f2c5f1ec2cd1365c67211fb7c2d4eb4))

## [1.138.1](https://github.com/Ironsail-llc/genus-os/compare/v1.138.0...v1.138.1) (2026-11-22)

### Bug Fixes

* **crm:** ask the platform company's engine for its agents (GEN-856) ([#905](https://github.com/Ironsail-llc/genus-os/issues/905)) ([873f5f7](https://github.com/Ironsail-llc/genus-os/commit/873f5f7ef84e720f5453107c8ec4cb9dc41366b8))

## [1.138.0](https://github.com/Ironsail-llc/genus-os/compare/v1.137.0...v1.138.0) (2026-11-22)

### Features

* **engine:** shared workspaces for reports, agents and tasks (GEN-841) ([#900](https://github.com/Ironsail-llc/genus-os/issues/900)) ([ee9720e](https://github.com/Ironsail-llc/genus-os/commit/ee9720e691dc3ecd377475a60d5f5024b8a1157e))

## [1.137.0](https://github.com/Ironsail-llc/genus-os/compare/v1.136.2...v1.137.0) (2026-11-19)

### Features

* **app:** command centre page for a parent tenant's operator (GEN-669) ([#887](https://github.com/Ironsail-llc/genus-os/issues/887)) ([c6386f3](https://github.com/Ironsail-llc/genus-os/commit/c6386f333a01852c4db9a5805084ceb4c73a0bc6)), closes [#886](https://github.com/Ironsail-llc/genus-os/issues/886)

## [1.136.2](https://github.com/Ironsail-llc/genus-os/compare/v1.136.1...v1.136.2) (2026-11-19)

### Bug Fixes

* **skills:** ship bundled skills in the wheel and image (GEN-685) ([#888](https://github.com/Ironsail-llc/genus-os/issues/888)) ([df59ace](https://github.com/Ironsail-llc/genus-os/commit/df59ace985217a5bb09bdbfb44e2eb5a56c68fe3))

## [1.136.1](https://github.com/Ironsail-llc/genus-os/compare/v1.136.0...v1.136.1) (2026-11-19)

### Bug Fixes

* **engine:** deny coding jobs the mounted Google Workspace credential (GEN-686) ([#889](https://github.com/Ironsail-llc/genus-os/issues/889)) ([7d93e25](https://github.com/Ironsail-llc/genus-os/commit/7d93e25c080ea85185e7ff7a9848fc2e6ebf75c5))

## [1.136.0](https://github.com/Ironsail-llc/genus-os/compare/v1.135.1...v1.136.0) (2026-11-19)

### Features

* **engine:** a parent tenant's agent sees and acts in its children (GEN-669) ([#886](https://github.com/Ironsail-llc/genus-os/issues/886)) ([5b3d023](https://github.com/Ironsail-llc/genus-os/commit/5b3d023fe35731434574d568b7e0a7f7f8c79c44))

## [1.135.1](https://github.com/Ironsail-llc/genus-os/compare/v1.135.0...v1.135.1) (2026-11-18)

### Bug Fixes

* **workflow:** rate-limited runs drain in order without loss (GEN-601) ([#872](https://github.com/Ironsail-llc/genus-os/issues/872)) ([9097a44](https://github.com/Ironsail-llc/genus-os/commit/9097a44f27d903cc932abc0d0cd7ebe5e7cae541))

## [1.135.0](https://github.com/Ironsail-llc/genus-os/compare/v1.134.0...v1.135.0) (2026-11-18)

### Features

* **engine:** truthful refusals, bounded context, scoped fence (GEN-590) ([#885](https://github.com/Ironsail-llc/genus-os/issues/885)) ([fb975b3](https://github.com/Ironsail-llc/genus-os/commit/fb975b3850661f60c0bd920df8297a999d1b02ed)), closes [#873](https://github.com/Ironsail-llc/genus-os/issues/873) [#874](https://github.com/Ironsail-llc/genus-os/issues/874) [#872](https://github.com/Ironsail-llc/genus-os/issues/872) [#874](https://github.com/Ironsail-llc/genus-os/issues/874)

## [1.134.0](https://github.com/Ironsail-llc/genus-os/compare/v1.133.0...v1.134.0) (2026-11-18)

### Features

* **helm:** run claude code review jobs on a hosted deployment (GEN-660) ([#882](https://github.com/Ironsail-llc/genus-os/issues/882)) ([4287d1e](https://github.com/Ironsail-llc/genus-os/commit/4287d1e4ec1ebdcd0f0fa249fb1e7c4ce26d132a))
* **pr-review:** paired comparison in the review status report (GEN-659) ([#881](https://github.com/Ironsail-llc/genus-os/issues/881)) ([235f728](https://github.com/Ironsail-llc/genus-os/commit/235f728f38d3c296283876bbb79085da921a32e7))

## [1.133.0](https://github.com/Ironsail-llc/genus-os/compare/v1.132.0...v1.133.0) (2026-11-18)

### Features

* **pr-review:** paired reviewers stay blind to each other (GEN-658) ([#879](https://github.com/Ironsail-llc/genus-os/issues/879)) ([6d89f65](https://github.com/Ironsail-llc/genus-os/commit/6d89f65080d871c27759c998f2efa49d3a1c09db))

## [1.132.0](https://github.com/Ironsail-llc/genus-os/compare/v1.131.0...v1.132.0) (2026-11-18)

### Features

* **engine:** add GPT-6.2 Sol to the catalog and apply when clauses per run (GEN-630) ([#880](https://github.com/Ironsail-llc/genus-os/issues/880)) ([b376f13](https://github.com/Ironsail-llc/genus-os/commit/b376f132cd1cc9898da7979a5a9fac9b92a9b25e))

## [1.131.0](https://github.com/Ironsail-llc/genus-os/compare/v1.130.0...v1.131.0) (2026-11-18)

### Features

* **engine:** fall back to a configured channel for alerts (GEN-522) ([#867](https://github.com/Ironsail-llc/genus-os/issues/867)) ([d825892](https://github.com/Ironsail-llc/genus-os/commit/d825892ef13c76afa41a14b166a4735ff3379264)), closes [#868](https://github.com/Ironsail-llc/genus-os/issues/868)

## [1.130.0](https://github.com/Ironsail-llc/genus-os/compare/v1.129.1...v1.130.0) (2026-11-14)

### Features

* **engine:** count rate-limit deferrals and warn in the doctor (GEN-524) ([#868](https://github.com/Ironsail-llc/genus-os/issues/868)) ([8e349b9](https://github.com/Ironsail-llc/genus-os/commit/8e349b9503c3f409cebf42116205f9e57ba08776)), closes [#867](https://github.com/Ironsail-llc/genus-os/issues/867)

## [1.129.1](https://github.com/Ironsail-llc/genus-os/compare/v1.129.0...v1.129.1) (2026-11-14)

### Bug Fixes

* **engine:** mypy attr-defined on playwright._impl._transport (GEN-509) ([#866](https://github.com/Ironsail-llc/genus-os/issues/866)) ([fc5b3a4](https://github.com/Ironsail-llc/genus-os/commit/fc5b3a4f68b1163f4adc90a73cecdc4bee21f49f)), closes [#864](https://github.com/Ironsail-llc/genus-os/issues/864)

## [1.129.0](https://github.com/Ironsail-llc/genus-os/compare/v1.128.2...v1.129.0) (2026-11-06)

### Features

* **engine:** priority service tier and a bedrock canvas model (GEN-472) ([#863](https://github.com/Ironsail-llc/genus-os/issues/863)) ([6915a1d](https://github.com/Ironsail-llc/genus-os/commit/6915a1d99c814279955d51fa4fa99ab31624aefb))

## [1.128.2](https://github.com/Ironsail-llc/genus-os/compare/v1.128.1...v1.128.2) (2026-11-06)

### Bug Fixes

* **engine:** tighten the host-exec environment (GEN-449) ([#862](https://github.com/Ironsail-llc/genus-os/issues/862)) ([cb6ecfa](https://github.com/Ironsail-llc/genus-os/commit/cb6ecfa6bee5e9e6a928c90904a7cfa5290a1e16))

## [1.128.1](https://github.com/Ironsail-llc/genus-os/compare/v1.128.0...v1.128.1) (2026-11-05)

### Bug Fixes

* **engine:** key agent_schedules by tenant and job (GEN-448) ([#861](https://github.com/Ironsail-llc/genus-os/issues/861)) ([77c6dbf](https://github.com/Ironsail-llc/genus-os/commit/77c6dbf825d3ecbf8cace107e8f63f31d73479dc))

## [1.128.0](https://github.com/Ironsail-llc/genus-os/compare/v1.127.1...v1.128.0) (2026-11-04)

### Features

* **engine:** catch-up run: speed, reliability, polish and owner agency (GEN-293) ([#849](https://github.com/Ironsail-llc/genus-os/issues/849)) ([b6286cc](https://github.com/Ironsail-llc/genus-os/commit/b6286cc5fd5eb3b4357702a2674f4f1b2ce201da)), closes [#804](https://github.com/Ironsail-llc/genus-os/issues/804) [#807](https://github.com/Ironsail-llc/genus-os/issues/807) [#820](https://github.com/Ironsail-llc/genus-os/issues/820) [#822](https://github.com/Ironsail-llc/genus-os/issues/822) [#817](https://github.com/Ironsail-llc/genus-os/issues/817) [#812](https://github.com/Ironsail-llc/genus-os/issues/812) [#811](https://github.com/Ironsail-llc/genus-os/issues/811) [#819](https://github.com/Ironsail-llc/genus-os/issues/819) [#823](https://github.com/Ironsail-llc/genus-os/issues/823) [#826](https://github.com/Ironsail-llc/genus-os/issues/826) [#827](https://github.com/Ironsail-llc/genus-os/issues/827) [#833](https://github.com/Ironsail-llc/genus-os/issues/833) [#835](https://github.com/Ironsail-llc/genus-os/issues/835) [#837](https://github.com/Ironsail-llc/genus-os/issues/837) [#824](https://github.com/Ironsail-llc/genus-os/issues/824) [#836](https://github.com/Ironsail-llc/genus-os/issues/836) [#825](https://github.com/Ironsail-llc/genus-os/issues/825) [#834](https://github.com/Ironsail-llc/genus-os/issues/834) [#831](https://github.com/Ironsail-llc/genus-os/issues/831) [#805](https://github.com/Ironsail-llc/genus-os/issues/805) [#829](https://github.com/Ironsail-llc/genus-os/issues/829) [#838](https://github.com/Ironsail-llc/genus-os/issues/838) [#813](https://github.com/Ironsail-llc/genus-os/issues/813) [#809](https://github.com/Ironsail-llc/genus-os/issues/809) [#814](https://github.com/Ironsail-llc/genus-os/issues/814) [#810](https://github.com/Ironsail-llc/genus-os/issues/810) [#816](https://github.com/Ironsail-llc/genus-os/issues/816) [#815](https://github.com/Ironsail-llc/genus-os/issues/815) [#832](https://github.com/Ironsail-llc/genus-os/issues/832) [#839](https://github.com/Ironsail-llc/genus-os/issues/839) [#843](https://github.com/Ironsail-llc/genus-os/issues/843) [#841](https://github.com/Ironsail-llc/genus-os/issues/841) [#840](https://github.com/Ironsail-llc/genus-os/issues/840) [#842](https://github.com/Ironsail-llc/genus-os/issues/842) [#844](https://github.com/Ironsail-llc/genus-os/issues/844) [#828](https://github.com/Ironsail-llc/genus-os/issues/828) [#410](https://github.com/Ironsail-llc/genus-os/issues/410)

## [1.127.1](https://github.com/Ironsail-llc/genus-os/compare/v1.127.0...v1.127.1) (2026-11-03)

### Bug Fixes

* **plugins:** scaffold new plugin workflows on ubuntu-26.04 (RD-3160) ([#859](https://github.com/Ironsail-llc/genus-os/issues/859)) ([7344508](https://github.com/Ironsail-llc/genus-os/commit/7344508e0f84e703b4b51de48617f04b5a5eb9f1))

## [1.127.0](https://github.com/Ironsail-llc/genus-os/compare/v1.126.0...v1.127.0) (2026-11-03)

### Features

* **platform:** hierarchical tenancy, shipped on (GEN-61) ([b499b28](https://github.com/Ironsail-llc/genus-os/commit/b499b289c7f7e48620d3758313e2748e9d19acea)), closes [#783](https://github.com/Ironsail-llc/genus-os/issues/783) [#785](https://github.com/Ironsail-llc/genus-os/issues/785) [#784](https://github.com/Ironsail-llc/genus-os/issues/784) [#821](https://github.com/Ironsail-llc/genus-os/issues/821)

## [1.126.0](https://github.com/Ironsail-llc/genus-os/compare/v1.125.1...v1.126.0) (2026-11-03)

### Features

* **cli:** scaffold ships knowledge/ and a reviewed_on doctor check (GEN-362) ([#852](https://github.com/Ironsail-llc/genus-os/issues/852)) ([6652d63](https://github.com/Ironsail-llc/genus-os/commit/6652d63f03a685fe83e8d5f4b3ffe68ec6ce63de))
* **crm:** cases convention, overdue-cases doctor check and task filter (GEN-359) ([#855](https://github.com/Ironsail-llc/genus-os/issues/855)) ([f5bfbf0](https://github.com/Ironsail-llc/genus-os/commit/f5bfbf0884a4b66b55ccf4462397feea4ec5f3dd))

## [1.125.1](https://github.com/Ironsail-llc/genus-os/compare/v1.125.0...v1.125.1) (2026-11-02)

### Bug Fixes

* **bridge:** serve agent manifests from the engine's workspace (GEN-333) ([#851](https://github.com/Ironsail-llc/genus-os/issues/851)) ([13bad31](https://github.com/Ironsail-llc/genus-os/commit/13bad310ca0defa130dee986e444769ce330bbdb))

## [1.125.0](https://github.com/Ironsail-llc/genus-os/compare/v1.124.0...v1.125.0) (2026-11-02)

### Features

* **engine:** concurrent hook workflows (GEN-331) ([2dbc376](https://github.com/Ironsail-llc/genus-os/commit/2dbc37668f962b4834e2da0eb1c3572bca0444d5))

## [1.124.0](https://github.com/Ironsail-llc/genus-os/compare/v1.123.0...v1.124.0) (2026-11-01)

### Features

* **cli:** scaffold writes programmatic.json and a release workflow (GEN-296) ([#847](https://github.com/Ironsail-llc/genus-os/issues/847)) ([8ba2ab3](https://github.com/Ironsail-llc/genus-os/commit/8ba2ab32cde9512b6f6cea2967b3a4ce97a5be75))
* **engine:** webhook receiver as its own process and chart component (GEN-276) ([#845](https://github.com/Ironsail-llc/genus-os/issues/845)) ([ca99c96](https://github.com/Ironsail-llc/genus-os/commit/ca99c96799a07fd687a466212ef2b55907f508d4)), closes [#846](https://github.com/Ironsail-llc/genus-os/issues/846)

## [1.123.0](https://github.com/Ironsail-llc/genus-os/compare/v1.122.0...v1.123.0) (2026-10-31)

### Features

* **dashboard:** secrets, chat files and tools, confirmed facts, release train (GEN-132) ([91408b3](https://github.com/Ironsail-llc/genus-os/commit/91408b39c41268476cec96d94ae459e1661dd606)), closes [#800](https://github.com/Ironsail-llc/genus-os/issues/800) [#801](https://github.com/Ironsail-llc/genus-os/issues/801) [#802](https://github.com/Ironsail-llc/genus-os/issues/802) [#803](https://github.com/Ironsail-llc/genus-os/issues/803) [#806](https://github.com/Ironsail-llc/genus-os/issues/806) [#808](https://github.com/Ironsail-llc/genus-os/issues/808)

## [1.122.0](https://github.com/Ironsail-llc/genus-os/compare/v1.121.0...v1.122.0) (2026-10-31)

### Features

* **dashboard:** runs, memory edit, refresh grace, config, logs pages (GEN-126) ([553c671](https://github.com/Ironsail-llc/genus-os/commit/553c67116add1b1a67ec35e2e1d2f4a68de37378)), closes [#795](https://github.com/Ironsail-llc/genus-os/issues/795) [#797](https://github.com/Ironsail-llc/genus-os/issues/797) [#792](https://github.com/Ironsail-llc/genus-os/issues/792) [#794](https://github.com/Ironsail-llc/genus-os/issues/794) [#793](https://github.com/Ironsail-llc/genus-os/issues/793) [#796](https://github.com/Ironsail-llc/genus-os/issues/796)

## [1.121.0](https://github.com/Ironsail-llc/genus-os/compare/v1.120.0...v1.121.0) (2026-10-31)

### Features

* **engine:** step io, run detail, tool failures, job runs (GEN-168) ([26926f5](https://github.com/Ironsail-llc/genus-os/commit/26926f5667a2f0177169879923adbd2744c17e64)), closes [#788](https://github.com/Ironsail-llc/genus-os/issues/788) [#789](https://github.com/Ironsail-llc/genus-os/issues/789) [#790](https://github.com/Ironsail-llc/genus-os/issues/790) [#791](https://github.com/Ironsail-llc/genus-os/issues/791)
* **platform:** hierarchical tenancy in one deployment (GEN-61) ([#771](https://github.com/Ironsail-llc/genus-os/issues/771)) ([986d2a1](https://github.com/Ironsail-llc/genus-os/commit/986d2a1070ae027e8d08298fb5df59628b81ed2a)), closes [#746](https://github.com/Ironsail-llc/genus-os/issues/746) [#747](https://github.com/Ironsail-llc/genus-os/issues/747) [#744](https://github.com/Ironsail-llc/genus-os/issues/744) [#745](https://github.com/Ironsail-llc/genus-os/issues/745) [#749](https://github.com/Ironsail-llc/genus-os/issues/749) [#748](https://github.com/Ironsail-llc/genus-os/issues/748)

## [1.120.0](https://github.com/Ironsail-llc/genus-os/compare/v1.119.0...v1.120.0) (2026-10-30)

### Features

* **dashboard:** side chat panel and the pages beside it (GEN-125) ([#779](https://github.com/Ironsail-llc/genus-os/issues/779)) ([a8e3211](https://github.com/Ironsail-llc/genus-os/commit/a8e32116b3a356381cdcb5cc3a2a5ef01acb37ea))

## [1.119.0](https://github.com/Ironsail-llc/genus-os/compare/v1.118.0...v1.119.0) (2026-10-30)

### Features

* **engine:** tenant inbox decisions, policy actors, approved trigger (GEN-85) ([#751](https://github.com/Ironsail-llc/genus-os/issues/751)) ([d8bc68f](https://github.com/Ironsail-llc/genus-os/commit/d8bc68f70e6d09bdf188d855f6399aa576ea2b64)), closes [#750](https://github.com/Ironsail-llc/genus-os/issues/750) [#750](https://github.com/Ironsail-llc/genus-os/issues/750) [#750](https://github.com/Ironsail-llc/genus-os/issues/750) [#763](https://github.com/Ironsail-llc/genus-os/issues/763)

## [1.118.0](https://github.com/Ironsail-llc/genus-os/compare/v1.117.0...v1.118.0) (2026-10-30)

### Features

* **app:** n8n monitor section and bridge routes (GEN-104) ([#755](https://github.com/Ironsail-llc/genus-os/issues/755)) ([54cfe81](https://github.com/Ironsail-llc/genus-os/commit/54cfe81e49ad5716afb1c9d2b612bc39c1d699ce))
* **engine:** agent tools to list, run and report on workflows (GEN-101) ([#753](https://github.com/Ironsail-llc/genus-os/issues/753)) ([faaf1b8](https://github.com/Ironsail-llc/genus-os/commit/faaf1b89563c0c6246f3250cd4feee665417b582))
* **engine:** email channel sends html with a per-send sender (GEN-119) ([#758](https://github.com/Ironsail-llc/genus-os/issues/758)) ([a9c9c30](https://github.com/Ironsail-llc/genus-os/commit/a9c9c3085712fe952cf33f151d3f8652c08d3717))
* **engine:** knowledge-base collections with hybrid search (GEN-105) ([#756](https://github.com/Ironsail-llc/genus-os/issues/756)) ([49edd6e](https://github.com/Ironsail-llc/genus-os/commit/49edd6e0be720fea32b6c401f9a65b7381dee30e))
* **engine:** ordered, remembered and capped channel conversations (GEN-102) ([#754](https://github.com/Ironsail-llc/genus-os/issues/754)) ([9a4bae9](https://github.com/Ironsail-llc/genus-os/commit/9a4bae9d3b15033140748796fb91d2d53a96ed38))
* **engine:** plugins overview for orion and the dashboard (GEN-107) ([#759](https://github.com/Ironsail-llc/genus-os/issues/759)) ([1286eb5](https://github.com/Ironsail-llc/genus-os/commit/1286eb5db5fec01f47e4d1ddb565ea87443068b3))
* **engine:** timestamped hex hmac webhook signature scheme (GEN-138) ([#762](https://github.com/Ironsail-llc/genus-os/issues/762)) ([482e7fb](https://github.com/Ironsail-llc/genus-os/commit/482e7fb4f86a9cf84e4c0310ab0d8e415f1af40f))
* **engine:** watch an external n8n instance (GEN-103) ([#760](https://github.com/Ironsail-llc/genus-os/issues/760)) ([7e45ce0](https://github.com/Ironsail-llc/genus-os/commit/7e45ce082b33db963badb939bab1a1b96df10e79))
* **plugins:** composable patch append and webhook drop-ins (GEN-100) ([#752](https://github.com/Ironsail-llc/genus-os/issues/752)) ([e3c61dc](https://github.com/Ironsail-llc/genus-os/commit/e3c61dc49c7504f9026746fb9597376fc2f1e45c))
* **plugins:** plugin state, fleet chain and phone opt-out primitives (GEN-106) ([#757](https://github.com/Ironsail-llc/genus-os/issues/757)) ([9bdc758](https://github.com/Ironsail-llc/genus-os/commit/9bdc7589d83494d9260d799394fe8b18b773bad8))

### Bug Fixes

* **platform:** bridge reaches the engine; pages, readiness, cache (GEN-130) ([#772](https://github.com/Ironsail-llc/genus-os/issues/772)) ([85e883a](https://github.com/Ironsail-llc/genus-os/commit/85e883a6396236c0dadae46bb46079cb171cfe6e)), closes [#764](https://github.com/Ironsail-llc/genus-os/issues/764)

## [1.117.0](https://github.com/Ironsail-llc/genus-os/compare/v1.116.2...v1.117.0) (2026-10-29)

### Features

* **engine:** unlock the assistant's tools, files, settings and jira (GEN-37) ([#741](https://github.com/Ironsail-llc/genus-os/issues/741)) ([a0a82bb](https://github.com/Ironsail-llc/genus-os/commit/a0a82bb964a643d1e8d3cd4b2b1281c15ad39af8)), closes [#742](https://github.com/Ironsail-llc/genus-os/issues/742) [#737](https://github.com/Ironsail-llc/genus-os/issues/737) [#735](https://github.com/Ironsail-llc/genus-os/issues/735) [#738](https://github.com/Ironsail-llc/genus-os/issues/738) [#736](https://github.com/Ironsail-llc/genus-os/issues/736) [#742](https://github.com/Ironsail-llc/genus-os/issues/742)

## [1.116.2](https://github.com/Ironsail-llc/genus-os/compare/v1.116.1...v1.116.2) (2026-10-29)

### Bug Fixes

* **deps:** patch frontend advisories published 2026-10-28 ([#743](https://github.com/Ironsail-llc/genus-os/issues/743)) ([2afe2a2](https://github.com/Ironsail-llc/genus-os/commit/2afe2a2194afa26c6cea27df82b4207f2acab098))

## [1.116.1](https://github.com/Ironsail-llc/genus-os/compare/v1.116.0...v1.116.1) (2026-10-28)

### Bug Fixes

* **app:** invites default to SSO, last a week, explain refusals (GEN-52) ([#740](https://github.com/Ironsail-llc/genus-os/issues/740)) ([59689ce](https://github.com/Ironsail-llc/genus-os/commit/59689ce1273b6f47a445c88ab273498742536db4))

### Performance Improvements

* **ci:** stop the release gate re-running what CI already ran ([#704](https://github.com/Ironsail-llc/genus-os/issues/704)) ([242b88a](https://github.com/Ironsail-llc/genus-os/commit/242b88ad7e74513d712a00c80a0b89b35e91b160))

## [1.116.0](https://github.com/Ironsail-llc/genus-os/compare/v1.115.0...v1.116.0) (2026-10-28)

### Features

* **engine:** gmail push ingest via pub/sub (GEN-36) ([#734](https://github.com/Ironsail-llc/genus-os/issues/734)) ([873ae97](https://github.com/Ironsail-llc/genus-os/commit/873ae970ee4022edf7342943f6348e7fb2aa6f4e))

### Bug Fixes

* **engine:** log a template that renders empty, document bounded replay (GEN-36) ([#733](https://github.com/Ironsail-llc/genus-os/issues/733)) ([445b8a1](https://github.com/Ironsail-llc/genus-os/commit/445b8a1b19316863245728ed477675227a4f1308)), closes [#732](https://github.com/Ironsail-llc/genus-os/issues/732)

## [1.115.0](https://github.com/Ironsail-llc/genus-os/compare/v1.114.0...v1.115.0) (2026-10-28)

### Features

* **engine:** hook-triggered workflows get the event and can requeue (GEN-36) ([#732](https://github.com/Ironsail-llc/genus-os/issues/732)) ([f405191](https://github.com/Ironsail-llc/genus-os/commit/f405191c306054bb70b91a26c93aeae05630c55a))

### Documentation

* **helm:** note the Google endpoints gws needs under default-deny egress ([#731](https://github.com/Ironsail-llc/genus-os/issues/731)) ([37b4d48](https://github.com/Ironsail-llc/genus-os/commit/37b4d4870b5541c846eddf6504f7e698ff9d0f40))

## [1.114.0](https://github.com/Ironsail-llc/genus-os/compare/v1.113.0...v1.114.0) (2026-10-28)

### Features

* **engine:** ship gws and Google Workspace creds (GEN-23) ([#729](https://github.com/Ironsail-llc/genus-os/issues/729)) ([baf133c](https://github.com/Ironsail-llc/genus-os/commit/baf133c3fc7405aa347e7471ef9b3d14b7933fcc)), closes [#726](https://github.com/Ironsail-llc/genus-os/issues/726) [#718](https://github.com/Ironsail-llc/genus-os/issues/718) [#720](https://github.com/Ironsail-llc/genus-os/issues/720) [#720](https://github.com/Ironsail-llc/genus-os/issues/720) [#721](https://github.com/Ironsail-llc/genus-os/issues/721)

## [1.113.0](https://github.com/Ironsail-llc/genus-os/compare/v1.112.0...v1.113.0) (2026-10-28)

### Features

* **plugins:** plugin agents, scaffold, cve bump, docs ([GO-22](https://ironsail.atlassian.net/browse/GO-22),[GO-29](https://ironsail.atlassian.net/browse/GO-29),[GO-30](https://ironsail.atlassian.net/browse/GO-30),[GO-32](https://ironsail.atlassian.net/browse/GO-32),GEN-3) ([#726](https://github.com/Ironsail-llc/genus-os/issues/726)) ([ea1afff](https://github.com/Ironsail-llc/genus-os/commit/ea1afff66404680533b51a3fb0cbf7086a3cb691)), closes [#714](https://github.com/Ironsail-llc/genus-os/issues/714) [#715](https://github.com/Ironsail-llc/genus-os/issues/715) [#713](https://github.com/Ironsail-llc/genus-os/issues/713) [#715](https://github.com/Ironsail-llc/genus-os/issues/715) [#716](https://github.com/Ironsail-llc/genus-os/issues/716)

## [1.112.0](https://github.com/Ironsail-llc/genus-os/compare/v1.111.0...v1.112.0) (2026-10-27)

### Features

* **engine:** per-channel webhook signature schemes and hook event payloads ([#711](https://github.com/Ironsail-llc/genus-os/issues/711)) ([379fa66](https://github.com/Ironsail-llc/genus-os/commit/379fa667106bf78e6e364c0bbc25fc1777127470))

### Bug Fixes

* **pr-review:** survive engine restarts and fetch heads the pull ref lags ([#719](https://github.com/Ironsail-llc/genus-os/issues/719)) ([44b5676](https://github.com/Ironsail-llc/genus-os/commit/44b56763dcbf4d0af8c24b23987fa12ba43c4e46))

## [1.111.0](https://github.com/Ironsail-llc/genus-os/compare/v1.110.2...v1.111.0) (2026-10-27)

### Features

* **helm:** extra volumes and mounts for the python workloads ([#710](https://github.com/Ironsail-llc/genus-os/issues/710)) ([c21a3a6](https://github.com/Ironsail-llc/genus-os/commit/c21a3a698f6af4a8aef347f4986973cf53a306ba))

## [1.110.2](https://github.com/Ironsail-llc/genus-os/compare/v1.110.1...v1.110.2) (2026-10-27)

### Bug Fixes

* **engine:** resolve the event bus redis url from redis settings ([#708](https://github.com/Ironsail-llc/genus-os/issues/708)) ([711e6c7](https://github.com/Ironsail-llc/genus-os/commit/711e6c746cef69f614744cd0d4503beafd612276))

## [1.110.1](https://github.com/Ironsail-llc/genus-os/compare/v1.110.0...v1.110.1) (2026-10-26)

### Bug Fixes

* **engine:** send reasoning_effort, not temperature, to OpenAI reasoners ([#707](https://github.com/Ironsail-llc/genus-os/issues/707)) ([d51bc69](https://github.com/Ironsail-llc/genus-os/commit/d51bc6966d23643c508fd89adfbf9e7b594f09ec))
* **engine:** ship google-auth so vertex_ai models can authenticate ([#699](https://github.com/Ironsail-llc/genus-os/issues/699)) ([b8e58da](https://github.com/Ironsail-llc/genus-os/commit/b8e58da48489ed301437cb3711566168e89ca79f))
* **helm:** mount DB CA bundle, env-hash migration Job, probe timeouts ([#706](https://github.com/Ironsail-llc/genus-os/issues/706)) ([afd4ac4](https://github.com/Ironsail-llc/genus-os/commit/afd4ac47f6da1f0870cac77ef4614d52dcea0460))

## [1.110.0](https://github.com/Ironsail-llc/genus-os/compare/v1.109.1...v1.110.0) (2026-10-26)

### Features

* **helm:** replace the Redis subchart with per-app Valkey ([#687](https://github.com/Ironsail-llc/genus-os/issues/687)) ([efbdd35](https://github.com/Ironsail-llc/genus-os/commit/efbdd3572d8d7c15e153a6a39db8cfda607be87b)), closes [#682](https://github.com/Ironsail-llc/genus-os/issues/682) [#686](https://github.com/Ironsail-llc/genus-os/issues/686)

### Bug Fixes

* **tests:** stop the fallback-wire test racing its own deadline ([#705](https://github.com/Ironsail-llc/genus-os/issues/705)) ([106efb2](https://github.com/Ironsail-llc/genus-os/commit/106efb29f3d1880266433311d94baa5ae67c6e26)), closes [#687](https://github.com/Ironsail-llc/genus-os/issues/687)

## [1.109.1](https://github.com/Ironsail-llc/genus-os/compare/v1.109.0...v1.109.1) (2026-10-26)

### Bug Fixes

* **app:** patch two CRITICAL advisories blocking the dashboard image ([#701](https://github.com/Ironsail-llc/genus-os/issues/701)) ([a0a6b58](https://github.com/Ironsail-llc/genus-os/commit/a0a6b5804971a88d603864bfacfea44563d36d4a))

### Documentation

* say that this repository is public, and that the boundary covers prose ([#685](https://github.com/Ironsail-llc/genus-os/issues/685)) ([da377cf](https://github.com/Ironsail-llc/genus-os/commit/da377cfb12a41920724bd7b13d11bcf23c00815f)), closes [#682](https://github.com/Ironsail-llc/genus-os/issues/682)

## [1.109.0](https://github.com/Ironsail-llc/genus-os/compare/v1.108.2...v1.109.0) (2026-10-26)

### Features

* **pr-review:** pr_review_status lists each posted review with its link ([#684](https://github.com/Ironsail-llc/genus-os/issues/684)) ([1faf922](https://github.com/Ironsail-llc/genus-os/commit/1faf9224de9a05e7c03343cf163603ea3801daee))
* **tasks:** opt-in guard reserving requires_human for money and signature work ([#675](https://github.com/Ironsail-llc/genus-os/issues/675)) ([fe7defb](https://github.com/Ironsail-llc/genus-os/commit/fe7defbc949db1ebfe21c9456961b1d76aa0d4c3))

### Bug Fixes

* **calendar:** the assistant organizes the meetings it books and turns transcription on ([#676](https://github.com/Ironsail-llc/genus-os/issues/676)) ([e455a4c](https://github.com/Ironsail-llc/genus-os/commit/e455a4cbafb520d52da6d8d57402bff0a0985f07)), closes [#579](https://github.com/Ironsail-llc/genus-os/issues/579)
* **ci:** cap litellm below 1.105.3 so completions work without mcp ([#691](https://github.com/Ironsail-llc/genus-os/issues/691)) ([6b2cdb2](https://github.com/Ironsail-llc/genus-os/commit/6b2cdb25325ba5d364fe4881eb758100df99e9d5))
* **ci:** test the locked dependency set and rescope the version gate ([#686](https://github.com/Ironsail-llc/genus-os/issues/686)) ([58f28f9](https://github.com/Ironsail-llc/genus-os/commit/58f28f9401501f849f4e13b90a00ce3e3e48f367)), closes [#682](https://github.com/Ironsail-llc/genus-os/issues/682) [#675](https://github.com/Ironsail-llc/genus-os/issues/675) [#676](https://github.com/Ironsail-llc/genus-os/issues/676) [#681](https://github.com/Ironsail-llc/genus-os/issues/681) [#682](https://github.com/Ironsail-llc/genus-os/issues/682)
* **devops-report:** deterministic weekly metrics, HR Claude-usage ingest, honest failures ([#688](https://github.com/Ironsail-llc/genus-os/issues/688)) ([2664321](https://github.com/Ironsail-llc/genus-os/commit/266432164685d50e76dfc66c04743b73c544b20e))
* **devops-report:** guard accepts trend and in-progress values a note cites ([#690](https://github.com/Ironsail-llc/genus-os/issues/690)) ([5bc67a6](https://github.com/Ironsail-llc/genus-os/commit/5bc67a6b878c3d65802a9038fcdfad54778d56d4))
* **pr-review:** review any pull request the bot is asked to review ([#681](https://github.com/Ironsail-llc/genus-os/issues/681)) ([b5cfb71](https://github.com/Ironsail-llc/genus-os/commit/b5cfb71f2dc530f2e7049ba440c694edd8075524))
* **pr-review:** review three at once and never drop a re-review request ([#677](https://github.com/Ironsail-llc/genus-os/issues/677)) ([cb5d5e2](https://github.com/Ironsail-llc/genus-os/commit/cb5d5e21c9f7357934683f0a5582b4433358547d))
* **scheduler:** crontab weekday numbers follow crontab (0/7 = Sunday) ([#689](https://github.com/Ironsail-llc/genus-os/issues/689)) ([e5b1c30](https://github.com/Ironsail-llc/genus-os/commit/e5b1c307c8272a6ab8eca4505e446d805ec3e1a5))

## [1.108.2](https://github.com/Ironsail-llc/genus-os/compare/v1.108.1...v1.108.2) (2026-10-09)

### Bug Fixes

* **pr-review:** review for blockers and highs, with a finish line on re-review ([#673](https://github.com/Ironsail-llc/genus-os/issues/673)) ([f182f89](https://github.com/Ironsail-llc/genus-os/commit/f182f89429fa5067ef65e0417f55189ebdbe907e)), closes [#2196](https://github.com/Ironsail-llc/genus-os/issues/2196) [#2143](https://github.com/Ironsail-llc/genus-os/issues/2143) [#812](https://github.com/Ironsail-llc/genus-os/issues/812)

## [1.108.1](https://github.com/Ironsail-llc/genus-os/compare/v1.108.0...v1.108.1) (2026-10-09)

### Bug Fixes

* **telegram:** render replies for a phone, never raw markdown ([#672](https://github.com/Ironsail-llc/genus-os/issues/672)) ([7b7b832](https://github.com/Ironsail-llc/genus-os/commit/7b7b832fa6e8d5a3604f60f4b48b3c1dfa4a890b))

## [1.108.0](https://github.com/Ironsail-llc/genus-os/compare/v1.107.0...v1.108.0) (2026-10-08)

### Features

* **pr-review:** watch several chat review channels ([#671](https://github.com/Ironsail-llc/genus-os/issues/671)) ([cc6ef01](https://github.com/Ironsail-llc/genus-os/commit/cc6ef01aaf58a7c96d7d43f4839728bf84961f4e))

### Bug Fixes

* **pr-review:** keep each finding's GitHub comment id ([#669](https://github.com/Ironsail-llc/genus-os/issues/669)) ([c30d729](https://github.com/Ironsail-llc/genus-os/commit/c30d7292f88d4eaebcd3c8df7b1ac5048a3ad1ca)), closes [#668](https://github.com/Ironsail-llc/genus-os/issues/668)

## [1.107.0](https://github.com/Ironsail-llc/genus-os/compare/v1.106.2...v1.107.0) (2026-10-08)

### Features

* **pr-review:** approve past minors and conflicts, acknowledge authors' answers ([#668](https://github.com/Ironsail-llc/genus-os/issues/668)) ([5cba3c5](https://github.com/Ironsail-llc/genus-os/commit/5cba3c5dc1ae40dcd3ec67e23f78bc2da63118b0))

## [1.106.2](https://github.com/Ironsail-llc/genus-os/compare/v1.106.1...v1.106.2) (2026-10-08)

### Bug Fixes

* **pr-review:** re-review requests in new messages, replies only in-thread ([#667](https://github.com/Ironsail-llc/genus-os/issues/667)) ([52134d5](https://github.com/Ironsail-llc/genus-os/commit/52134d5963db2f74c8af2c9a20c7d6c3f9c804ba))

## [1.106.1](https://github.com/Ironsail-llc/genus-os/compare/v1.106.0...v1.106.1) (2026-10-08)

### Bug Fixes

* **workspace:** never drop unseen mail at the ingest high-water mark ([#666](https://github.com/Ironsail-llc/genus-os/issues/666)) ([e0f791c](https://github.com/Ironsail-llc/genus-os/commit/e0f791c88ee11063c5a43b3d61d7ac23b027f0f1)), closes [#662](https://github.com/Ironsail-llc/genus-os/issues/662)

### Tests

* **live:** microsoft 365 dev-tenant smoke suite ([#665](https://github.com/Ironsail-llc/genus-os/issues/665)) ([1ce95e7](https://github.com/Ironsail-llc/genus-os/commit/1ce95e7c11146dbae6c4058b1a4ab19a04ddf870))

## [1.106.0](https://github.com/Ironsail-llc/genus-os/compare/v1.105.0...v1.106.0) (2026-10-08)

### Features

* **engine:** provider-aware verification, email channel and prompts ([#663](https://github.com/Ironsail-llc/genus-os/issues/663)) ([66f41b6](https://github.com/Ironsail-llc/genus-os/commit/66f41b66f12d943cc718f6760f0ea2ef8cf61644)), closes [#660](https://github.com/Ironsail-llc/genus-os/issues/660) [#661](https://github.com/Ironsail-llc/genus-os/issues/661) [#661](https://github.com/Ironsail-llc/genus-os/issues/661) [#660](https://github.com/Ironsail-llc/genus-os/issues/660) [#660](https://github.com/Ironsail-llc/genus-os/issues/660) [#661](https://github.com/Ironsail-llc/genus-os/issues/661) [#661](https://github.com/Ironsail-llc/genus-os/issues/661) [#661](https://github.com/Ironsail-llc/genus-os/issues/661)
* **templates:** provider-neutral mail and calendar in shipped agents ([#664](https://github.com/Ironsail-llc/genus-os/issues/664)) ([f25ef91](https://github.com/Ironsail-llc/genus-os/commit/f25ef9146c01a4ddbd2bd630e90d2cac5deb76d4))
* **workspace:** m365 connect command and doctor check ([#655](https://github.com/Ironsail-llc/genus-os/issues/655)) ([bae93b4](https://github.com/Ironsail-llc/genus-os/commit/bae93b455e329b355ba8d1bb3ec16a414137fd1d))
* **workspace:** microsoft 365 mail and calendar ([#660](https://github.com/Ironsail-llc/genus-os/issues/660)) ([a85c691](https://github.com/Ironsail-llc/genus-os/commit/a85c691553728061e50d624b3e28c0331105f060)), closes [#658](https://github.com/Ironsail-llc/genus-os/issues/658) [#658](https://github.com/Ironsail-llc/genus-os/issues/658) [#658](https://github.com/Ironsail-llc/genus-os/issues/658) [#658](https://github.com/Ironsail-llc/genus-os/issues/658) [#658](https://github.com/Ironsail-llc/genus-os/issues/658) [#655](https://github.com/Ironsail-llc/genus-os/issues/655) [#658](https://github.com/Ironsail-llc/genus-os/issues/658)
* **workspace:** platform delta ingestion for microsoft 365 ([#662](https://github.com/Ironsail-llc/genus-os/issues/662)) ([38bdc80](https://github.com/Ironsail-llc/genus-os/commit/38bdc801a7eed257e4666f64359f0697654a85a7)), closes [#658](https://github.com/Ironsail-llc/genus-os/issues/658) [#658](https://github.com/Ironsail-llc/genus-os/issues/658)

### Code Refactoring

* **workspace:** transport seam behind gws tools ([#656](https://github.com/Ironsail-llc/genus-os/issues/656)) ([55046fd](https://github.com/Ironsail-llc/genus-os/commit/55046fd69705b12cc0b7d0357aa8aaa2bea632ab)), closes [#651](https://github.com/Ironsail-llc/genus-os/issues/651)

### Tests

* **autonomy:** match the verification code as a whole token, not a substring ([#659](https://github.com/Ironsail-llc/genus-os/issues/659)) ([d2a3bdd](https://github.com/Ironsail-llc/genus-os/commit/d2a3bddac7a230ca4c020eacf7aa380e16f5e945))
* **gws:** characterization goldens for gmail and calendar paths ([#651](https://github.com/Ironsail-llc/genus-os/issues/651)) ([84154f6](https://github.com/Ironsail-llc/genus-os/commit/84154f6c7a6853f12bdb1e1054e4c10c78de1ce5))
* **workspace:** provider contract suite and a no-google acceptance test ([#661](https://github.com/Ironsail-llc/genus-os/issues/661)) ([4e68a23](https://github.com/Ironsail-llc/genus-os/commit/4e68a230bd68348c0781351046b81122fa4a19f7)), closes [#660](https://github.com/Ironsail-llc/genus-os/issues/660) [#660](https://github.com/Ironsail-llc/genus-os/issues/660) [#660](https://github.com/Ironsail-llc/genus-os/issues/660)

## [1.105.0](https://github.com/Ironsail-llc/genus-os/compare/v1.104.0...v1.105.0) (2026-10-08)

### Features

* **crm:** provider-neutral calendar event identity ([#650](https://github.com/Ironsail-llc/genus-os/issues/650)) ([5dd9dd9](https://github.com/Ironsail-llc/genus-os/commit/5dd9dd98a88847ff488bd4611848006d5715c724))
* **workspace:** entra app-only auth and graph client ([#652](https://github.com/Ironsail-llc/genus-os/issues/652)) ([2d9f38e](https://github.com/Ironsail-llc/genus-os/commit/2d9f38e55c863253772b4fbcc629cc6d7a325ed0))

### Bug Fixes

* **app:** bump next to 16.3.8 for the og image rce advisory ([#653](https://github.com/Ironsail-llc/genus-os/issues/653)) ([428472b](https://github.com/Ironsail-llc/genus-os/commit/428472baa59dba900462882763282ac68dca20e3))
* **pr-review:** never strand a pull request on a stale written review ([#657](https://github.com/Ironsail-llc/genus-os/issues/657)) ([34d484b](https://github.com/Ironsail-llc/genus-os/commit/34d484b15e75023310f2b7c16fa033ba3b849756)), closes [impetus-one#2135](https://github.com/Ironsail-llc/impetus-one/issues/2135)

### Code Refactoring

* **tools:** derive every gws guard table from tool families ([#654](https://github.com/Ironsail-llc/genus-os/issues/654)) ([0ebf04f](https://github.com/Ironsail-llc/genus-os/commit/0ebf04f6385c4203573a0cca49be832820c2c732))

## [1.104.0](https://github.com/Ironsail-llc/genus-os/compare/v1.103.0...v1.104.0) (2026-10-07)

### Features

* **agents:** pr-reviewer suite — Claude Code reviews, live GitHub posting, Chat + Telegram ([#638](https://github.com/Ironsail-llc/genus-os/issues/638)) ([9e384d3](https://github.com/Ironsail-llc/genus-os/commit/9e384d3ce5ecf5c4b6fbbe07814603e0b755ab64)), closes [#637](https://github.com/Ironsail-llc/genus-os/issues/637) [#636](https://github.com/Ironsail-llc/genus-os/issues/636)
* **autonomy:** personal autonomous execution, with the owner's switch in charge ([#626](https://github.com/Ironsail-llc/genus-os/issues/626)) ([dcdcf6e](https://github.com/Ironsail-llc/genus-os/commit/dcdcf6e89ed7f19bc51dde9f806ddc1ad6f0529c)), closes [#604](https://github.com/Ironsail-llc/genus-os/issues/604) [#605](https://github.com/Ironsail-llc/genus-os/issues/605) [#606](https://github.com/Ironsail-llc/genus-os/issues/606) [#607](https://github.com/Ironsail-llc/genus-os/issues/607) [#608](https://github.com/Ironsail-llc/genus-os/issues/608) [#609](https://github.com/Ironsail-llc/genus-os/issues/609) [#611](https://github.com/Ironsail-llc/genus-os/issues/611) [#612](https://github.com/Ironsail-llc/genus-os/issues/612) [#613](https://github.com/Ironsail-llc/genus-os/issues/613) [#614](https://github.com/Ironsail-llc/genus-os/issues/614) [#615](https://github.com/Ironsail-llc/genus-os/issues/615) [#616](https://github.com/Ironsail-llc/genus-os/issues/616) [#617](https://github.com/Ironsail-llc/genus-os/issues/617) [#618](https://github.com/Ironsail-llc/genus-os/issues/618) [#619](https://github.com/Ironsail-llc/genus-os/issues/619) [#620](https://github.com/Ironsail-llc/genus-os/issues/620) [619/#621](https://github.com/619/genus-os/issues/621)
* **engine:** claude_code tool — Robothor drives Claude Code to verified completion ([#637](https://github.com/Ironsail-llc/genus-os/issues/637)) ([91f73b5](https://github.com/Ironsail-llc/genus-os/commit/91f73b5e26325926b51685bb1b7d4b5f4764aa95))
* **engine:** fold mid-run chat messages into the live run ([#631](https://github.com/Ironsail-llc/genus-os/issues/631)) ([6119a1b](https://github.com/Ironsail-llc/genus-os/commit/6119a1b4e1713807d8d7a71e04a179022603e784))
* **github:** diff and review-posting tools ([#636](https://github.com/Ironsail-llc/genus-os/issues/636)) ([e77e879](https://github.com/Ironsail-llc/genus-os/commit/e77e87979ee450e3097b18a037c7abd8791d182a))
* **tools:** full calendar control — update, respond, direct attendee adds ([#645](https://github.com/Ironsail-llc/genus-os/issues/645)) ([6a908d5](https://github.com/Ironsail-llc/genus-os/commit/6a908d5e1a096137c2f4b78237abe1f172954e72))

### Bug Fixes

* **ci:** main green again — unblock releases ([#649](https://github.com/Ironsail-llc/genus-os/issues/649)) ([3d65346](https://github.com/Ironsail-llc/genus-os/commit/3d65346ef862b06aa6472803f9c9361e4e09b3f1)), closes [#630](https://github.com/Ironsail-llc/genus-os/issues/630) [#643](https://github.com/Ironsail-llc/genus-os/issues/643)
* **crm:** block agent/system senders in person validation ([#642](https://github.com/Ironsail-llc/genus-os/issues/642)) ([990c8eb](https://github.com/Ironsail-llc/genus-os/commit/990c8eb4ccb1b0aed51f973be041e0195327de0e))
* **engine:** desktop and browser helpers stop inheriting the fleet env ([#623](https://github.com/Ironsail-llc/genus-os/issues/623)) ([1648100](https://github.com/Ironsail-llc/genus-os/commit/1648100dd86e27731c5b63e432fbd00e99efd3c1))
* **engine:** exempt offload read-backs from re-thinning ([#627](https://github.com/Ironsail-llc/genus-os/issues/627)) ([c92d218](https://github.com/Ironsail-llc/genus-os/commit/c92d218de619e50f616575050f65a3f808cffb15))
* **engine:** key the browser profile dir by agent, not by run ([#629](https://github.com/Ironsail-llc/genus-os/issues/629)) ([4767664](https://github.com/Ironsail-llc/genus-os/commit/4767664b77efb150b0bd0f59ccbc65c2ab94a905)), closes [#626](https://github.com/Ironsail-llc/genus-os/issues/626) [#628](https://github.com/Ironsail-llc/genus-os/issues/628) [#628](https://github.com/Ironsail-llc/genus-os/issues/628)
* **engine:** pr reviewer and claude code go-live bugs ([#639](https://github.com/Ironsail-llc/genus-os/issues/639)) ([07c8995](https://github.com/Ironsail-llc/genus-os/commit/07c8995661936b8409ede66f86fc0391be7dab2d))
* **engine:** price goal request reservations in tokens, not bytes ([#632](https://github.com/Ironsail-llc/genus-os/issues/632)) ([a6ce9d1](https://github.com/Ironsail-llc/genus-os/commit/a6ce9d1f1b1643da479317527e947b5e59e9c42f))
* **engine:** self-fix by default and stop blocking sql words in echo text ([#644](https://github.com/Ironsail-llc/genus-os/issues/644)) ([09eb28c](https://github.com/Ironsail-llc/genus-os/commit/09eb28caa017e413c3344571375d4330b4d3c342))
* **helm:** the chat canvas shows what the agent draws ([#648](https://github.com/Ironsail-llc/genus-os/issues/648)) ([eace6be](https://github.com/Ironsail-llc/genus-os/commit/eace6bef890a41b5db990554d0c94b3423725d6e))
* **infra:** host exec can write home; genus config names and applies drop-ins ([#643](https://github.com/Ironsail-llc/genus-os/issues/643)) ([d316ee9](https://github.com/Ironsail-llc/genus-os/commit/d316ee9ea8708681cd9d354804ab8a2207280076))
* **pr-review:** brief the reviewer fully and calibrate severity ([#640](https://github.com/Ironsail-llc/genus-os/issues/640)) ([7976e34](https://github.com/Ironsail-llc/genus-os/commit/7976e34b67b6ba428c2a32a85cb6e00b7aa78771))
* **pr-review:** retry GitHub 5xx on posting and resume instead of re-reviewing ([#641](https://github.com/Ironsail-llc/genus-os/issues/641)) ([0ab20e5](https://github.com/Ironsail-llc/genus-os/commit/0ab20e57d3ee749addaede6ad1cc7815efb69b6c)), closes [#2142](https://github.com/Ironsail-llc/genus-os/issues/2142) [#2157](https://github.com/Ironsail-llc/genus-os/issues/2157) [#2142](https://github.com/Ironsail-llc/genus-os/issues/2142)

## [1.103.0](https://github.com/Ironsail-llc/genus-os/compare/v1.102.1...v1.103.0) (2026-09-21)

### Features

* **sales:** add native sales intelligence subsystem ([#624](https://github.com/Ironsail-llc/genus-os/issues/624)) ([1e9f132](https://github.com/Ironsail-llc/genus-os/commit/1e9f1321a3e4a4cab21f15cfc7ef582bc56baf0f))

## [1.102.1](https://github.com/Ironsail-llc/genus-os/compare/v1.102.0...v1.102.1) (2026-09-21)

### Bug Fixes

* **engine:** bound confirmed attendee updates and reduce request overhead ([#610](https://github.com/Ironsail-llc/genus-os/issues/610)) ([568f8af](https://github.com/Ironsail-llc/genus-os/commit/568f8af48e32e31de8ec2c46600d8081a0118fae))

## [1.102.0](https://github.com/Ironsail-llc/genus-os/compare/v1.101.1...v1.102.0) (2026-09-21)

### Features

* **goals:** add durable short and long term goal pursuit ([#603](https://github.com/Ironsail-llc/genus-os/issues/603)) ([bc3d26d](https://github.com/Ironsail-llc/genus-os/commit/bc3d26d6d00903c8bdf5f6e66dfbd2012c9007ae))

## [1.101.1](https://github.com/Ironsail-llc/genus-os/compare/v1.101.0...v1.101.1) (2026-09-20)

### Bug Fixes

* **flags:** re-date three overdue promotions with their real gates ([#622](https://github.com/Ironsail-llc/genus-os/issues/622)) ([22b59a2](https://github.com/Ironsail-llc/genus-os/commit/22b59a20a36501e1756bb9beae1bca3d8fd5aec6))

## [1.101.0](https://github.com/Ironsail-llc/genus-os/compare/v1.100.2...v1.101.0) (2026-09-20)

### Features

* **engine:** a snippet's spawned curl is evidence too, and a crash keeps it ([#602](https://github.com/Ironsail-llc/genus-os/issues/602)) ([b792d90](https://github.com/Ironsail-llc/genus-os/commit/b792d90ab469ede6449c394c48f88a2e90cf094a))

### Documentation

* **bench:** per-task Hermes data is not published, and that is checked ([#456](https://github.com/Ironsail-llc/genus-os/issues/456)) ([83cf3ce](https://github.com/Ironsail-llc/genus-os/commit/83cf3ce0514e7e77a5020ee8c07fbf08782a1fb6))

## [1.100.2](https://github.com/Ironsail-llc/genus-os/compare/v1.100.1...v1.100.2) (2026-09-18)

### Bug Fixes

* **engine:** a summary that counts categories is not a verdict on an item ([#601](https://github.com/Ironsail-llc/genus-os/issues/601)) ([0ba9410](https://github.com/Ironsail-llc/genus-os/commit/0ba94106fe80c61deff3ce3da313d841f7031e04)), closes [#597](https://github.com/Ironsail-llc/genus-os/issues/597) [#597](https://github.com/Ironsail-llc/genus-os/issues/597)

## [1.100.1](https://github.com/Ironsail-llc/genus-os/compare/v1.100.0...v1.100.1) (2026-09-18)

### Bug Fixes

* **engine:** a second stop signal within the drain is the same stop, not a failure ([#600](https://github.com/Ironsail-llc/genus-os/issues/600)) ([ade9e58](https://github.com/Ironsail-llc/genus-os/commit/ade9e58780ec8cdfdcdbbca19c00b31dedbcca1c)), closes [#598](https://github.com/Ironsail-llc/genus-os/issues/598) [#598](https://github.com/Ironsail-llc/genus-os/issues/598)

## [1.100.0](https://github.com/Ironsail-llc/genus-os/compare/v1.99.6...v1.100.0) (2026-09-18)

### Features

* **engine:** a snippet's own HTTP writes must be read back too ([#599](https://github.com/Ironsail-llc/genus-os/issues/599)) ([acf8abb](https://github.com/Ironsail-llc/genus-os/commit/acf8abb7a6adf622a9a1bc51bf756015ae6f6562))

## [1.99.6](https://github.com/Ironsail-llc/genus-os/compare/v1.99.5...v1.99.6) (2026-09-18)

### Bug Fixes

* **systemd:** a deploy restarts each unit once; the engine stops cleanly ([#598](https://github.com/Ironsail-llc/genus-os/issues/598)) ([a3adcc4](https://github.com/Ironsail-llc/genus-os/commit/a3adcc4d4dda5ecb233e8aa897afcc5d2bc4e0a5)), closes [#1](https://github.com/Ironsail-llc/genus-os/issues/1) [#2](https://github.com/Ironsail-llc/genus-os/issues/2)

## [1.99.5](https://github.com/Ironsail-llc/genus-os/compare/v1.99.4...v1.99.5) (2026-09-17)

### Bug Fixes

* **engine:** a block's own id field names the item it decides ([#597](https://github.com/Ironsail-llc/genus-os/issues/597)) ([c0ef7fc](https://github.com/Ironsail-llc/genus-os/commit/c0ef7fc17d10b3673992a08dcdb9469b0a6e37e5)), closes [#595](https://github.com/Ironsail-llc/genus-os/issues/595)

## [1.99.4](https://github.com/Ironsail-llc/genus-os/compare/v1.99.3...v1.99.4) (2026-09-17)

### Bug Fixes

* **skills:** agent-created skills live in the instance, not the platform ([#596](https://github.com/Ironsail-llc/genus-os/issues/596)) ([5c3c7f4](https://github.com/Ironsail-llc/genus-os/commit/5c3c7f401edf418c04a4705e7598a238c510217a))

## [1.99.3](https://github.com/Ironsail-llc/genus-os/compare/v1.99.2...v1.99.3) (2026-09-17)

### Bug Fixes

* **engine:** section verdicts reach items; an override must name why ([#595](https://github.com/Ironsail-llc/genus-os/issues/595)) ([ef2885d](https://github.com/Ironsail-llc/genus-os/commit/ef2885d0de7688f62074c8634de8423b6be8e2e6)), closes [#590](https://github.com/Ironsail-llc/genus-os/issues/590)

## [1.99.2](https://github.com/Ironsail-llc/genus-os/compare/v1.99.1...v1.99.2) (2026-09-17)

### Bug Fixes

* **backup:** the base backup probes the directory it writes under ([#594](https://github.com/Ironsail-llc/genus-os/issues/594)) ([a74ca6a](https://github.com/Ironsail-llc/genus-os/commit/a74ca6ae5aa5eeda46fe554eda9de187056fe256))
* **bench:** the bundled benchmark defaults name a model that still exists ([#592](https://github.com/Ironsail-llc/genus-os/issues/592)) ([190d923](https://github.com/Ironsail-llc/genus-os/commit/190d92336278f8075844f20bcae2d1c86080ca69)), closes [#495](https://github.com/Ironsail-llc/genus-os/issues/495)
* **flags:** value-set flags audit by value; per-user sessions in the drop-in ([#591](https://github.com/Ironsail-llc/genus-os/issues/591)) ([d9b6802](https://github.com/Ironsail-llc/genus-os/commit/d9b6802547df2e7504729d5556ebeb859bf56b78))

### Documentation

* **templates:** the conversation resolver decides borderline threads ([#593](https://github.com/Ironsail-llc/genus-os/issues/593)) ([3562ae1](https://github.com/Ironsail-llc/genus-os/commit/3562ae1afde0253cec6ee345395d792cbe541091))

## [1.99.1](https://github.com/Ironsail-llc/genus-os/compare/v1.99.0...v1.99.1) (2026-09-17)

### Bug Fixes

* **doctor:** approval gates are opt-in, never a recommendation ([#589](https://github.com/Ironsail-llc/genus-os/issues/589)) ([893a51b](https://github.com/Ironsail-llc/genus-os/commit/893a51bbc4c810147729a5084ad18f0ffb907393)), closes [#579](https://github.com/Ironsail-llc/genus-os/issues/579)
* **engine:** provenance markers count, and a hedged verdict is asked to decide ([#590](https://github.com/Ironsail-llc/genus-os/issues/590)) ([59a8668](https://github.com/Ironsail-llc/genus-os/commit/59a8668fb83b8f23a6fb39fd2810a7991ed7b768)), closes [#585](https://github.com/Ironsail-llc/genus-os/issues/585)
* **tools:** observed evidence outranks filenames, and view_image can always see ([#588](https://github.com/Ironsail-llc/genus-os/issues/588)) ([c6fa9c7](https://github.com/Ironsail-llc/genus-os/commit/c6fa9c7976f6e3937cdf503568d9a2ffc6491a7d)), closes [#586](https://github.com/Ironsail-llc/genus-os/issues/586)

## [1.99.0](https://github.com/Ironsail-llc/genus-os/compare/v1.98.0...v1.99.0) (2026-09-17)

### Features

* **engine:** the deadline ends the run with its best artefact ([#587](https://github.com/Ironsail-llc/genus-os/issues/587)) ([a6ea46d](https://github.com/Ironsail-llc/genus-os/commit/a6ea46d812b496e3bdc240b91e6e95f82d4cfea2))

## [1.98.0](https://github.com/Ironsail-llc/genus-os/compare/v1.97.0...v1.98.0) (2026-09-17)

### Features

* **engine:** lossless shell output, and a run that observes before it reports ([#585](https://github.com/Ironsail-llc/genus-os/issues/585)) ([91b2366](https://github.com/Ironsail-llc/genus-os/commit/91b23666b86ce661008b65d427b43e6a977c6880)), closes [#580](https://github.com/Ironsail-llc/genus-os/issues/580)

### Bug Fixes

* **bench:** the task image provides the environment warm-ups assume ([#584](https://github.com/Ironsail-llc/genus-os/issues/584)) ([a9a1689](https://github.com/Ironsail-llc/genus-os/commit/a9a1689549cf5269eb5f3212622850e0b8d0b1cf)), closes [#580](https://github.com/Ironsail-llc/genus-os/issues/580)
* **tools:** analyze_image answers from the caller's choices, with a reason ([#586](https://github.com/Ironsail-llc/genus-os/issues/586)) ([54aba41](https://github.com/Ironsail-llc/genus-os/commit/54aba41e11302fe747943597c30ba53104ae0d9b))

## [1.97.0](https://github.com/Ironsail-llc/genus-os/compare/v1.96.0...v1.97.0) (2026-09-17)

### Features

* **engine:** parallel tool calls per turn and tool access from code ([#583](https://github.com/Ironsail-llc/genus-os/issues/583)) ([db027de](https://github.com/Ironsail-llc/genus-os/commit/db027de926778e2d5e2b0269c6a1091db18c5b09))

## [1.96.0](https://github.com/Ironsail-llc/genus-os/compare/v1.95.0...v1.96.0) (2026-09-17)

### Features

* **engine:** deliverable contracts check the shape the task named ([#580](https://github.com/Ironsail-llc/genus-os/issues/580)) ([157274e](https://github.com/Ironsail-llc/genus-os/commit/157274e4e545a68dc65adcd0a22a9f49576f4c85))

### Bug Fixes

* **engine:** the local fallback compacts to its own window ([#582](https://github.com/Ironsail-llc/genus-os/issues/582)) ([c0343d4](https://github.com/Ironsail-llc/genus-os/commit/c0343d436821b70dea39677d611c144946510d24))

## [1.95.0](https://github.com/Ironsail-llc/genus-os/compare/v1.94.0...v1.95.0) (2026-09-16)

### Features

* **tools:** analyze_image answers one question about many images ([#581](https://github.com/Ironsail-llc/genus-os/issues/581)) ([9c280c0](https://github.com/Ironsail-llc/genus-os/commit/9c280c03cf1ce4de44cf094f72053c49d7a31d5e))

## [1.94.0](https://github.com/Ironsail-llc/genus-os/compare/v1.93.0...v1.94.0) (2026-09-16)

### Features

* **tools:** gmail, calendar and tool search that tell the truth ([#579](https://github.com/Ironsail-llc/genus-os/issues/579)) ([58b2f67](https://github.com/Ironsail-llc/genus-os/commit/58b2f673af2c946ca58ed92cc773b45647c3bc41))

## [1.93.0](https://github.com/Ironsail-llc/genus-os/compare/v1.92.0...v1.93.0) (2026-09-16)

### Features

* **telegram:** photos and files travel both ways as attachments the agent can use ([#578](https://github.com/Ironsail-llc/genus-os/issues/578)) ([34a11c9](https://github.com/Ironsail-llc/genus-os/commit/34a11c9898c0c97e78b99e7e5e7c687d01be2f0a)), closes [#576](https://github.com/Ironsail-llc/genus-os/issues/576)

## [1.92.0](https://github.com/Ironsail-llc/genus-os/compare/v1.91.0...v1.92.0) (2026-09-16)

### Features

* **secrets:** the vault is the store the agent manages; env is bootstrap only ([#576](https://github.com/Ironsail-llc/genus-os/issues/576)) ([85e2e6b](https://github.com/Ironsail-llc/genus-os/commit/85e2e6bd1099fc1c13f7089c33d409ee4282f291))

### Documentation

* enterprise guide set, published operator docs, release notes by audience ([#577](https://github.com/Ironsail-llc/genus-os/issues/577)) ([0a1fcfa](https://github.com/Ironsail-llc/genus-os/commit/0a1fcfaecad55ba38fd603940c029ca071ade919)), closes [#576](https://github.com/Ironsail-llc/genus-os/issues/576)

## [1.91.0](https://github.com/Ironsail-llc/genus-os/compare/v1.90.0...v1.91.0) (2026-09-15)

### Features

* **agents:** bundle export, install from a path or url, and a share route ([#574](https://github.com/Ironsail-llc/genus-os/issues/574)) ([d48661d](https://github.com/Ironsail-llc/genus-os/commit/d48661d463e3b176536154e5d53af0f0e5997ecd))
* **channels:** microsoft teams as a plugin channel ([#573](https://github.com/Ironsail-llc/genus-os/issues/573)) ([b7cb9a7](https://github.com/Ironsail-llc/genus-os/commit/b7cb9a7161b59fc4bd431015db23cdf7db034ec5))

### Bug Fixes

* **engine:** the read short-circuit answers short after its first resend ([#575](https://github.com/Ironsail-llc/genus-os/issues/575)) ([e276d16](https://github.com/Ironsail-llc/genus-os/commit/e276d16e25720a5e25de5a97c8cf4cc4d9fae3ae))

## [1.90.0](https://github.com/Ironsail-llc/genus-os/compare/v1.89.0...v1.90.0) (2026-09-15)

### Features

* **engine:** repeat-call guard, pace-aware deadline notes, and bounded tool timeouts ([#571](https://github.com/Ironsail-llc/genus-os/issues/571)) ([80120e1](https://github.com/Ironsail-llc/genus-os/commit/80120e18c4d970e2b246df54640e82572de2d2cf))
* **plugins:** install from the registry in the Helm ([#572](https://github.com/Ironsail-llc/genus-os/issues/572)) ([b0cef1f](https://github.com/Ironsail-llc/genus-os/commit/b0cef1fe82d382ef6e4bcfcd625240d3996767f6)), closes [#569](https://github.com/Ironsail-llc/genus-os/issues/569) [#568](https://github.com/Ironsail-llc/genus-os/issues/568)

## [1.89.0](https://github.com/Ironsail-llc/genus-os/compare/v1.88.0...v1.89.0) (2026-09-15)

### Features

* **plugins:** signed registry index, install and remove, scan verdict ([#569](https://github.com/Ironsail-llc/genus-os/issues/569)) ([dfa54f0](https://github.com/Ironsail-llc/genus-os/commit/dfa54f09e41df837c2883eb173b0545ef2bd4b9a)), closes [#566](https://github.com/Ironsail-llc/genus-os/issues/566)

## [1.88.0](https://github.com/Ironsail-llc/genus-os/compare/v1.87.0...v1.88.0) (2026-09-15)

### Features

* **helm:** plugins page with record, enable, disable and reload ([#568](https://github.com/Ironsail-llc/genus-os/issues/568)) ([6eb2e89](https://github.com/Ironsail-llc/genus-os/commit/6eb2e899f21b66725d16a84791b145280f92c4b2)), closes [#566](https://github.com/Ironsail-llc/genus-os/issues/566)

## [1.87.0](https://github.com/Ironsail-llc/genus-os/compare/v1.86.0...v1.87.0) (2026-09-15)

### Features

* **helm:** memory browser with forget, audit views, and logs ([#567](https://github.com/Ironsail-llc/genus-os/issues/567)) ([a5ad124](https://github.com/Ironsail-llc/genus-os/commit/a5ad124d90047d0d531a739f6e8d4568a448a09c)), closes [#565](https://github.com/Ironsail-llc/genus-os/issues/565)
* **plugins:** lockfile with enable/disable, doctor checks, admin API ([#566](https://github.com/Ironsail-llc/genus-os/issues/566)) ([4a306c5](https://github.com/Ironsail-llc/genus-os/commit/4a306c5b9b5ad7b9582896b35c3903781a0040f0))

## [1.86.0](https://github.com/Ironsail-llc/genus-os/compare/v1.85.0...v1.86.0) (2026-09-15)

### Features

* **bridge:** memory forget, flag audit, CSV export and logs API ([#565](https://github.com/Ironsail-llc/genus-os/issues/565)) ([31799ff](https://github.com/Ironsail-llc/genus-os/commit/31799ff13bdcb069e1c1971c0b4d8b020d2f6bfc))

## [1.85.0](https://github.com/Ironsail-llc/genus-os/compare/v1.84.0...v1.85.0) (2026-09-15)

### Features

* **bridge:** settings schema, values with provenance, and atomic patch ([#562](https://github.com/Ironsail-llc/genus-os/issues/562)) ([d3c1955](https://github.com/Ironsail-llc/genus-os/commit/d3c19554e575460e5a2c31e63b5dcd68bbf82f0d))
* **helm:** config form from the settings schema, and a flags page ([#564](https://github.com/Ironsail-llc/genus-os/issues/564)) ([5a2ca65](https://github.com/Ironsail-llc/genus-os/commit/5a2ca6549acf00f5f45fe6a8bf55acdd20cb620e)), closes [#562](https://github.com/Ironsail-llc/genus-os/issues/562)

### Bug Fixes

* **engine:** git and cloud credential files are secret paths ([#563](https://github.com/Ironsail-llc/genus-os/issues/563)) ([d013321](https://github.com/Ironsail-llc/genus-os/commit/d01332179d0d061fe573d5b0f376d89b47c9926e)), closes [537/#538](https://github.com/537/genus-os/issues/538)

## [1.84.0](https://github.com/Ironsail-llc/genus-os/compare/v1.83.0...v1.84.0) (2026-09-15)

### Features

* **helm:** chat with any agent and answer escalations in place ([#561](https://github.com/Ironsail-llc/genus-os/issues/561)) ([4e72cc3](https://github.com/Ironsail-llc/genus-os/commit/4e72cc358e1c2f7acdd1a06afc56d89ac96675af))

## [1.83.0](https://github.com/Ironsail-llc/genus-os/compare/v1.82.1...v1.83.0) (2026-09-15)

### Features

* **helm:** channels and users pages with verify, pairing and invites ([#560](https://github.com/Ironsail-llc/genus-os/issues/560)) ([7d6ab15](https://github.com/Ironsail-llc/genus-os/commit/7d6ab156e2de5d3b31854a878f9bc068843962e7))

## [1.82.1](https://github.com/Ironsail-llc/genus-os/compare/v1.82.0...v1.82.1) (2026-09-15)

### Bug Fixes

* **engine:** a running row that never produced a step is reaped in 15 min ([#559](https://github.com/Ironsail-llc/genus-os/issues/559)) ([a883c1f](https://github.com/Ironsail-llc/genus-os/commit/a883c1f5ae746f40cf94b1979ca4f9b7afc670d6))

## [1.82.0](https://github.com/Ironsail-llc/genus-os/compare/v1.81.0...v1.82.0) (2026-09-15)

### Features

* **bridge:** channels status and verify; users and roles API ([#558](https://github.com/Ironsail-llc/genus-os/issues/558)) ([b355767](https://github.com/Ironsail-llc/genus-os/commit/b3557678c6156514c03f3028efa99175180826e6))
* **helm:** automations with ran, delivered and completed ([#557](https://github.com/Ironsail-llc/genus-os/issues/557)) ([f5e89e0](https://github.com/Ironsail-llc/genus-os/commit/f5e89e0ae4678f53595f011adf5ee2c76173bf73))

### Bug Fixes

* **bench:** a pod that lost its database is rebuilt, not benchmarked ([#555](https://github.com/Ironsail-llc/genus-os/issues/555)) ([de3c232](https://github.com/Ironsail-llc/genus-os/commit/de3c232c336ec8f369f66614ce7c2794a5ebb34c))

## [1.81.0](https://github.com/Ironsail-llc/genus-os/compare/v1.80.0...v1.81.0) (2026-09-15)

### Features

* **helm:** inbox answers approvals and questions in place ([#552](https://github.com/Ironsail-llc/genus-os/issues/552)) ([ab0ca2e](https://github.com/Ironsail-llc/genus-os/commit/ab0ca2e9a7b8482863f77685141e9f5482a7c82c)), closes [520/#521](https://github.com/520/genus-os/issues/521)

### Bug Fixes

* **engine:** litellm never fetches its price list at import ([#556](https://github.com/Ironsail-llc/genus-os/issues/556)) ([43c8d13](https://github.com/Ironsail-llc/genus-os/commit/43c8d130dcf18d3b45419de5eb32822205d40009))
* **helm:** a marker's nested arrays no longer leak into the chat ([#554](https://github.com/Ironsail-llc/genus-os/issues/554)) ([a69f79f](https://github.com/Ironsail-llc/genus-os/commit/a69f79f080ec7b6a23e519dbde6d53f99c2737c8))
* **memory:** canvas markers never reach a chat; identity blocks cannot rot ([#553](https://github.com/Ironsail-llc/genus-os/issues/553)) ([6904fa9](https://github.com/Ironsail-llc/genus-os/commit/6904fa97a8cb3c953c9cdfb91899c3ebbc975cdf))

## [1.80.0](https://github.com/Ironsail-llc/genus-os/compare/v1.79.0...v1.80.0) (2026-09-14)

### Features

* **helm:** agents create, edit, run and retire from three fields ([#551](https://github.com/Ironsail-llc/genus-os/issues/551)) ([4f34cb1](https://github.com/Ironsail-llc/genus-os/commit/4f34cb1d352217694e64dc96a86555871e56a3c4)), closes [#518](https://github.com/Ironsail-llc/genus-os/issues/518)

## [1.79.0](https://github.com/Ironsail-llc/genus-os/compare/v1.78.0...v1.79.0) (2026-09-14)

### Features

* **helm:** settings providers page with keys and test connection ([#546](https://github.com/Ironsail-llc/genus-os/issues/546)) ([33ce4b4](https://github.com/Ironsail-llc/genus-os/commit/33ce4b46f657e2bfcb00abd45cfc3a8e353cb01b)), closes [#545](https://github.com/Ironsail-llc/genus-os/issues/545) [#545](https://github.com/Ironsail-llc/genus-os/issues/545)
* **providers:** the fleet default model block is readable, not only writable ([#545](https://github.com/Ironsail-llc/genus-os/issues/545)) ([e3bd91f](https://github.com/Ironsail-llc/genus-os/commit/e3bd91f4f9a17a1d8378546258c589900083b630))

### Bug Fixes

* **engine:** the warmup preamble is the engine's turn, not the user's words ([#547](https://github.com/Ironsail-llc/genus-os/issues/547)) ([f0d3f0f](https://github.com/Ironsail-llc/genus-os/commit/f0d3f0fb6e95bc378ad24647a156e1d3bd4af256)), closes [#540](https://github.com/Ironsail-llc/genus-os/issues/540) [#540](https://github.com/Ironsail-llc/genus-os/issues/540) [#540](https://github.com/Ironsail-llc/genus-os/issues/540)
* **helm:** a page's reads are not actions, so they are not rate-limited ([#549](https://github.com/Ironsail-llc/genus-os/issues/549)) ([8d4b7e5](https://github.com/Ironsail-llc/genus-os/commit/8d4b7e5726b50fd0d9a4c4530490101165d016df))
* **providers:** the engine remembers the last test of a stored key ([#550](https://github.com/Ironsail-llc/genus-os/issues/550)) ([5d56fdb](https://github.com/Ironsail-llc/genus-os/commit/5d56fdb2e5bafc88bfed3e50b43e09c94a77deb6))
* **search:** the Brave quota is known in advance, not discovered by failing ([#548](https://github.com/Ironsail-llc/genus-os/issues/548)) ([1028a60](https://github.com/Ironsail-llc/genus-os/commit/1028a60151d0f024d11b4031eea94d0d46c3a08c))

## [1.78.0](https://github.com/Ironsail-llc/genus-os/compare/v1.77.5...v1.78.0) (2026-09-14)

### Features

* **helm:** url-synced views, sidebar groups, settings container ([#542](https://github.com/Ironsail-llc/genus-os/issues/542)) ([3c16561](https://github.com/Ironsail-llc/genus-os/commit/3c165610ff18f600ce5a36fe1764f73f1a2846cf))

### Bug Fixes

* **detectors:** a guardrail refusal is not a tool failure ([#544](https://github.com/Ironsail-llc/genus-os/issues/544)) ([7741df3](https://github.com/Ironsail-llc/genus-os/commit/7741df3fec59ce2c3bade16cff7de9e327749155))
* **doctor:** search.provider looks where the engine looks for the key ([#543](https://github.com/Ironsail-llc/genus-os/issues/543)) ([6af4b95](https://github.com/Ironsail-llc/genus-os/commit/6af4b957733080b3735ce8912a311ce3c1b71ec1)), closes [#540](https://github.com/Ironsail-llc/genus-os/issues/540)
* **engine:** search survives a Brave rate limit; engine context is attributed ([#540](https://github.com/Ironsail-llc/genus-os/issues/540)) ([53f3b79](https://github.com/Ironsail-llc/genus-os/commit/53f3b79c5a4ca87a66884fe2d17ea5be67daaf65))

## [1.77.5](https://github.com/Ironsail-llc/genus-os/compare/v1.77.4...v1.77.5) (2026-09-14)

### Bug Fixes

* **chat:** the in-memory session map is a bounded LRU cache over the store ([#536](https://github.com/Ironsail-llc/genus-os/issues/536)) ([f99aeee](https://github.com/Ironsail-llc/genus-os/commit/f99aeeeb8c2c195436ca6ede607e5ce2c99b1036)), closes [#522](https://github.com/Ironsail-llc/genus-os/issues/522)
* **engine:** registering models litellm does not know no longer warns ([#539](https://github.com/Ironsail-llc/genus-os/issues/539)) ([34b9314](https://github.com/Ironsail-llc/genus-os/commit/34b93149f89dc4574c57ea42d02bfbfef273137a))
* **guardrails:** agents never read credential files; warnings are recorded ([#537](https://github.com/Ironsail-llc/genus-os/issues/537)) ([bc852f7](https://github.com/Ironsail-llc/genus-os/commit/bc852f7fc7e92c435238f6bbe7d5078211dd8779)), closes [#534](https://github.com/Ironsail-llc/genus-os/issues/534)
* **guardrails:** runtime-directory files are secret by name, not by location ([#538](https://github.com/Ironsail-llc/genus-os/issues/538)) ([9df695b](https://github.com/Ironsail-llc/genus-os/commit/9df695b09189eceda63cd9d7adb9d5607dda2c5b))

## [1.77.4](https://github.com/Ironsail-llc/genus-os/compare/v1.77.3...v1.77.4) (2026-09-14)

### Bug Fixes

* **db:** every tenant table carries the tenant_isolation policy ([#535](https://github.com/Ironsail-llc/genus-os/issues/535)) ([9ae10c8](https://github.com/Ironsail-llc/genus-os/commit/9ae10c8a3e268d1749d5833ffccf837c33f86bb1))

## [1.77.3](https://github.com/Ironsail-llc/genus-os/compare/v1.77.2...v1.77.3) (2026-09-14)

### Bug Fixes

* **engine:** the verification retry demands the deliverable, not a reply ([#534](https://github.com/Ironsail-llc/genus-os/issues/534)) ([360c2a3](https://github.com/Ironsail-llc/genus-os/commit/360c2a3a524f2fb6d8de827f5eb46970eac4debd)), closes [#527](https://github.com/Ironsail-llc/genus-os/issues/527)

## [1.77.2](https://github.com/Ironsail-llc/genus-os/compare/v1.77.1...v1.77.2) (2026-09-14)

### Bug Fixes

* **compaction:** the reasoning-only re-ask uses the provider-aware thinking kwargs ([#533](https://github.com/Ironsail-llc/genus-os/issues/533)) ([2783e77](https://github.com/Ironsail-llc/genus-os/commit/2783e776e7790f2ef0de1c98bbebc2f3608d7b87))

## [1.77.1](https://github.com/Ironsail-llc/genus-os/compare/v1.77.0...v1.77.1) (2026-09-13)

### Bug Fixes

* **llm:** a reasoning-only reply is not an empty one, and attempts are recorded ([#531](https://github.com/Ironsail-llc/genus-os/issues/531)) ([635d534](https://github.com/Ironsail-llc/genus-os/commit/635d534b0e8333d0bdade5ce02da6bbe499b48e5)), closes [#529](https://github.com/Ironsail-llc/genus-os/issues/529)

## [1.77.0](https://github.com/Ironsail-llc/genus-os/compare/v1.76.2...v1.77.0) (2026-09-13)

### Features

* **warmup:** agents see engine uptime, version and model reach as facts ([#530](https://github.com/Ironsail-llc/genus-os/issues/530)) ([8b625d1](https://github.com/Ironsail-llc/genus-os/commit/8b625d13cbc07909c27062311c61bda7292eb3da))

### Bug Fixes

* **benchmark:** every benchmark task run is scoped to the sandbox tenant ([#528](https://github.com/Ironsail-llc/genus-os/issues/528)) ([60c738c](https://github.com/Ironsail-llc/genus-os/commit/60c738caf38dc46a6484f65b71f58f359dd47d92)), closes [#506](https://github.com/Ironsail-llc/genus-os/issues/506)

## [1.76.2](https://github.com/Ironsail-llc/genus-os/compare/v1.76.1...v1.76.2) (2026-09-13)

### Bug Fixes

* **delivery:** a thin announce reply falls back to the note the run wrote ([#524](https://github.com/Ironsail-llc/genus-os/issues/524)) ([e24d962](https://github.com/Ironsail-llc/genus-os/commit/e24d962f36f3574667e11797b5ab9a159b49d83c))
* **workflow:** a step cannot outspend its workflow, and steps are visible while running ([#529](https://github.com/Ironsail-llc/genus-os/issues/529)) ([eecc6cc](https://github.com/Ironsail-llc/genus-os/commit/eecc6ccbf374853a12140687ef1bc451d87a92d7))

## [1.76.1](https://github.com/Ironsail-llc/genus-os/compare/v1.76.0...v1.76.1) (2026-09-13)

### Bug Fixes

* **crm:** person and task lookups refuse a non-uuid id before the query ([#527](https://github.com/Ironsail-llc/genus-os/issues/527)) ([808a0d2](https://github.com/Ironsail-llc/genus-os/commit/808a0d20c4e30e3c9feada44e17b63e470616c3e))

## [1.76.0](https://github.com/Ironsail-llc/genus-os/compare/v1.75.0...v1.76.0) (2026-09-13)

### Features

* **channels:** email as a delivery target with dnc check ([#523](https://github.com/Ironsail-llc/genus-os/issues/523)) ([3435210](https://github.com/Ironsail-llc/genus-os/commit/343521036dbee158d6bba8d4eb0205bf957d1857))

### Bug Fixes

* **guardrails:** the credential detector ignores placeholders, type names and labels ([#526](https://github.com/Ironsail-llc/genus-os/issues/526)) ([fecfb92](https://github.com/Ironsail-llc/genus-os/commit/fecfb927849ef19560c9bd55f9c4c3fd76ac2bdc))
* **memory:** remote generation reports the caller's budget and reserves headroom ([#525](https://github.com/Ironsail-llc/genus-os/issues/525)) ([bfe4b0d](https://github.com/Ironsail-llc/genus-os/commit/bfe4b0db56108ca4573661389678147d9011e066))

## [1.75.0](https://github.com/Ironsail-llc/genus-os/compare/v1.74.0...v1.75.0) (2026-09-13)

### Features

* **webchat:** per-user sessions, webchat channel and ask over sse ([#522](https://github.com/Ironsail-llc/genus-os/issues/522)) ([563dd17](https://github.com/Ironsail-llc/genus-os/commit/563dd17fa6c0934220f3b71626b60b5008330a0c))

## [1.74.0](https://github.com/Ironsail-llc/genus-os/compare/v1.73.0...v1.74.0) (2026-09-13)

### Features

* **channels:** access policy, pairing, generic identity table and bridge routes ([#521](https://github.com/Ironsail-llc/genus-os/issues/521)) ([df24d47](https://github.com/Ironsail-llc/genus-os/commit/df24d477006a6aa2369930b2ce16a33b22973704))

## [1.73.0](https://github.com/Ironsail-llc/genus-os/compare/v1.72.0...v1.73.0) (2026-09-13)

### Features

* **tools:** ask_user tool and escalation over channel ask ([#520](https://github.com/Ironsail-llc/genus-os/issues/520)) ([76c72dd](https://github.com/Ironsail-llc/genus-os/commit/76c72dd3cb22f31f073652617d99b08805fcf1b5))

## [1.72.0](https://github.com/Ironsail-llc/genus-os/compare/v1.71.0...v1.72.0) (2026-09-13)

### Features

* **channels:** slack as a delivery target with verify and genus channel cli ([#519](https://github.com/Ironsail-llc/genus-os/issues/519)) ([d922374](https://github.com/Ironsail-llc/genus-os/commit/d922374f3f7edff847962506da23fa810fb47cab))

## [1.71.0](https://github.com/Ironsail-llc/genus-os/compare/v1.70.0...v1.71.0) (2026-09-13)

### Features

* **engine:** agent manifest API and scheduler add/replace reconcile ([#518](https://github.com/Ironsail-llc/genus-os/issues/518)) ([2995ad7](https://github.com/Ironsail-llc/genus-os/commit/2995ad7dd66f072e1936ec96e8ddb1b3c93ac030))

## [1.70.0](https://github.com/Ironsail-llc/genus-os/compare/v1.69.2...v1.70.0) (2026-09-13)

### Features

* **channels:** protocol, registry, telegram wrapper and delivery by channel ([#517](https://github.com/Ironsail-llc/genus-os/issues/517)) ([46d5f46](https://github.com/Ironsail-llc/genus-os/commit/46d5f46d7a69fb91b9d673185a880265ba062176))

### Documentation

* install, doctor and configuration pages point at one path ([#516](https://github.com/Ironsail-llc/genus-os/issues/516)) ([0c8a93c](https://github.com/Ironsail-llc/genus-os/commit/0c8a93cc3dda766b3d6d3e5cdc09409f8f5d7397))

## [1.69.2](https://github.com/Ironsail-llc/genus-os/compare/v1.69.1...v1.69.2) (2026-09-12)

### Bug Fixes

* **deploy:** promote release values to 1.69.1 so the gate clears and images rebuild ([#515](https://github.com/Ironsail-llc/genus-os/issues/515)) ([cabd427](https://github.com/Ironsail-llc/genus-os/commit/cabd427ebe61c61bad5438c4697d9db92532842a)), closes [#513](https://github.com/Ironsail-llc/genus-os/issues/513)
* **docker:** the python image applies debian security upgrades first ([#513](https://github.com/Ironsail-llc/genus-os/issues/513)) ([67eccbb](https://github.com/Ironsail-llc/genus-os/commit/67eccbb406bd66f10de2833b97773a9d562d444d)), closes [#511](https://github.com/Ironsail-llc/genus-os/issues/511)

## [1.69.1](https://github.com/Ironsail-llc/genus-os/compare/v1.69.0...v1.69.1) (2026-09-12)

### Bug Fixes

* **deploy:** promote release values to 1.69.0 so the gate clears and images rebuild ([#512](https://github.com/Ironsail-llc/genus-os/issues/512)) ([1fd8030](https://github.com/Ironsail-llc/genus-os/commit/1fd8030ca52717bd47fcb8c2a4358d6f630be9ac)), closes [#511](https://github.com/Ironsail-llc/genus-os/issues/511)
* **docker:** the python image copies the readme pyproject actually names ([#511](https://github.com/Ironsail-llc/genus-os/issues/511)) ([cee75e5](https://github.com/Ironsail-llc/genus-os/commit/cee75e52bdf34aec4c4ec185c4883c6f4ed8f02a)), closes [#476](https://github.com/Ironsail-llc/genus-os/issues/476) [#509](https://github.com/Ironsail-llc/genus-os/issues/509)

## [1.69.0](https://github.com/Ironsail-llc/genus-os/compare/v1.68.0...v1.69.0) (2026-09-12)

### Features

* **auth:** local email and password login with owner MFA ([#499](https://github.com/Ironsail-llc/genus-os/issues/499)) ([b109999](https://github.com/Ironsail-llc/genus-os/commit/b109999eceade99c1e2515759cf1e6192d51d9ef))
* **config:** genus config get/set/explain/validate; telegram optional ([#498](https://github.com/Ironsail-llc/genus-os/issues/498)) ([7cef08a](https://github.com/Ironsail-llc/genus-os/commit/7cef08a2fe2538f018e6d29fc08dd0a72fd6d66c)), closes [#492](https://github.com/Ironsail-llc/genus-os/issues/492)
* **doctor:** genus doctor with a pluggable check registry and --fix ([#503](https://github.com/Ironsail-llc/genus-os/issues/503)) ([e00b579](https://github.com/Ironsail-llc/genus-os/commit/e00b57908b4575bf6bc1d9e26df51e081c953c55))
* **engine:** provider keys and models API with a real test connection ([#494](https://github.com/Ironsail-llc/genus-os/issues/494)) ([fd11992](https://github.com/Ironsail-llc/genus-os/commit/fd119926400e647484c1b811f3fb82842769e538))
* **helm:** first-run setup wizard and setup token ([#505](https://github.com/Ironsail-llc/genus-os/issues/505)) ([861aae7](https://github.com/Ironsail-llc/genus-os/commit/861aae7d7bca840b82c8a4f6796524f386dfff59))
* **init:** compose substrate with a migrate service, ready gate and first-run link ([#508](https://github.com/Ironsail-llc/genus-os/issues/508)) ([b9482eb](https://github.com/Ironsail-llc/genus-os/commit/b9482ebadfb80df1cd733469deab43e10532b364))
* **init:** two-phase init wizard with a real provider probe and a first-run link ([#507](https://github.com/Ironsail-llc/genus-os/issues/507)) ([4b9f932](https://github.com/Ironsail-llc/genus-os/commit/4b9f932072c22a79f76bf4dcfaf2882094f33874))
* **manifests:** one schema validator, enforced behind a mode ladder ([#496](https://github.com/Ironsail-llc/genus-os/issues/496)) ([1c4230a](https://github.com/Ironsail-llc/genus-os/commit/1c4230ac22ef72cf8f4e2776769d7196b58dd533)), closes [#495](https://github.com/Ironsail-llc/genus-os/issues/495)
* **models:** add DeepSeek V4.1 Flash and GLM 5.3 Flash to the picker ([#495](https://github.com/Ironsail-llc/genus-os/issues/495)) ([8756d5d](https://github.com/Ironsail-llc/genus-os/commit/8756d5dbf3ea2a5153fd679b090ded7888872087))
* **secrets:** env-file, vault and sops backends behind one accessor ([#502](https://github.com/Ironsail-llc/genus-os/issues/502)) ([bb4bed7](https://github.com/Ironsail-llc/genus-os/commit/bb4bed76fab2cfae17698e9e989f4c1184eb5ce4))

### Bug Fixes

* **benchmark:** benchmark runs never write into a production tenant ([#506](https://github.com/Ironsail-llc/genus-os/issues/506)) ([9786cbd](https://github.com/Ironsail-llc/genus-os/commit/9786cbdb2c7bd81e18e218e4078c9d0e5fb85359))
* **config:** validate probes /ready before the auth-gated /health ([#500](https://github.com/Ironsail-llc/genus-os/issues/500)) ([11ed46d](https://github.com/Ironsail-llc/genus-os/commit/11ed46d9779d968207bf34d82df3340df8b908ae))
* **engine:** chat turns carry no alert-triage block ([#504](https://github.com/Ironsail-llc/genus-os/issues/504)) ([1c358e7](https://github.com/Ironsail-llc/genus-os/commit/1c358e74da93d24370060a150cb6f0d51a4cbf26))
* **systemd:** the bridge unit runs the workspace venv, not a nested one ([#501](https://github.com/Ironsail-llc/genus-os/issues/501)) ([fdf5971](https://github.com/Ironsail-llc/genus-os/commit/fdf5971f191a63214225a3d87058de39bf978d02)), closes [#499](https://github.com/Ironsail-llc/genus-os/issues/499)
* **tests:** owner config never leaks the instance into platform tests ([#497](https://github.com/Ironsail-llc/genus-os/issues/497)) ([f6fac2e](https://github.com/Ironsail-llc/genus-os/commit/f6fac2e03429d9c53815c2a779833c35bcb67983))

## [1.68.0](https://github.com/Ironsail-llc/genus-os/compare/v1.67.0...v1.68.0) (2026-09-11)

### Features

* **settings:** typed settings model that declares every env var ([#492](https://github.com/Ironsail-llc/genus-os/issues/492)) ([eface8d](https://github.com/Ironsail-llc/genus-os/commit/eface8d8a1f099b038f18202cd59ed4c95d5b1fa))

### Bug Fixes

* **engine:** sandbox refusals are not tool degradation; failures carry a reason ([#493](https://github.com/Ironsail-llc/genus-os/issues/493)) ([93221aa](https://github.com/Ironsail-llc/genus-os/commit/93221aaa6f76973620a564f2a6949c6f267b2161))
* **tools:** browser search tries Startpage when Bing drops the place ([#491](https://github.com/Ironsail-llc/genus-os/issues/491)) ([749b270](https://github.com/Ironsail-llc/genus-os/commit/749b270ef5ffac8722b441dbb013079fba4d6abf))

## [1.67.0](https://github.com/Ironsail-llc/genus-os/compare/v1.66.0...v1.67.0) (2026-09-11)

### Features

* **cli:** add the genus console script and make the wheel PyPI-ready ([#476](https://github.com/Ironsail-llc/genus-os/issues/476)) ([4f85f6e](https://github.com/Ironsail-llc/genus-os/commit/4f85f6e7bfd55fd6eaf5c913ec577a8d335e4842))
* **migrate:** one migrator; initdb snapshots retired ([#480](https://github.com/Ironsail-llc/genus-os/issues/480)) ([cf0cfa7](https://github.com/Ironsail-llc/genus-os/commit/cf0cfa78c284214bfc0b57c2106406c209dfa124))
* **tools:** web_search grades results and falls back to the browser ([#489](https://github.com/Ironsail-llc/genus-os/issues/489)) ([fa8f069](https://github.com/Ironsail-llc/genus-os/commit/fa8f06969cbf8638f24cad94302a1f33a96cbab0)), closes [#488](https://github.com/Ironsail-llc/genus-os/issues/488)

### Bug Fixes

* **app:** remove the duplicated picomatch entry from the lockfile ([#486](https://github.com/Ironsail-llc/genus-os/issues/486)) ([e5044ad](https://github.com/Ironsail-llc/genus-os/commit/e5044ad94ed845c38e85119a8fd3ffafbfdd7a00)), closes [#475](https://github.com/Ironsail-llc/genus-os/issues/475) [#474](https://github.com/Ironsail-llc/genus-os/issues/474)
* **auth:** sign-in uses the public origin; secrets load before services ([#483](https://github.com/Ironsail-llc/genus-os/issues/483)) ([678021a](https://github.com/Ironsail-llc/genus-os/commit/678021a45d171e87b11d513f4f3f66a6ed05e10d))
* **bridge:** secrets write-only to humans; every mutation gated ([#477](https://github.com/Ironsail-llc/genus-os/issues/477)) ([ad9cc46](https://github.com/Ironsail-llc/genus-os/commit/ad9cc4696baf43ee0b9115548796f7b885bc4610))
* **ci:** bump js-yaml to 4.3.2 in the release-tooling lockfile ([#472](https://github.com/Ironsail-llc/genus-os/issues/472)) ([9222df2](https://github.com/Ironsail-llc/genus-os/commit/9222df22bb510dd69813531e51b8f0326773236d))
* **cli:** preset install needs no source; advice names genusos ([#478](https://github.com/Ironsail-llc/genus-os/issues/478)) ([0464d65](https://github.com/Ironsail-llc/genus-os/commit/0464d652d7910ca5bd75c1b54e96dfb627686111))
* **engine:** pass reasoning_content back to thinking-mode providers ([#487](https://github.com/Ironsail-llc/genus-os/issues/487)) ([e964d82](https://github.com/Ironsail-llc/genus-os/commit/e964d82a3d515dd1f3c6cfca21a57792bc1287a7))
* **helm:** health probes read readiness bodies; off is not down ([#490](https://github.com/Ironsail-llc/genus-os/issues/490)) ([61dcea9](https://github.com/Ironsail-llc/genus-os/commit/61dcea949da0387fdacee0a8f53664b4af0ecb89))
* **helm:** the home shows real data; canvas states are visible ([#485](https://github.com/Ironsail-llc/genus-os/issues/485)) ([9773276](https://github.com/Ironsail-llc/genus-os/commit/9773276bf2dcd804d387f076b583d6ea4c1f227b))
* **tools:** web_fetch pins the vetted IP without losing the hostname ([#488](https://github.com/Ironsail-llc/genus-os/issues/488)) ([beeb541](https://github.com/Ironsail-llc/genus-os/commit/beeb541b8bcf09d13e849fed85372b82288a1099))

### Documentation

* make the published docs true; check every quoted command in CI ([#481](https://github.com/Ironsail-llc/genus-os/issues/481)) ([c6fe52e](https://github.com/Ironsail-llc/genus-os/commit/c6fe52e3bc6e60c8613edecacbaef4886f285cb3))
* **specs:** productization gap analysis vs OpenClaw v2 and Grok Bot ([#470](https://github.com/Ironsail-llc/genus-os/issues/470)) ([824ffcb](https://github.com/Ironsail-llc/genus-os/commit/824ffcbac4ff2582cc409482dc278b81840388c0))

### Code Refactoring

* **core:** remove vendor vestiges; gate the core-instance boundary ([#479](https://github.com/Ironsail-llc/genus-os/issues/479)) ([47da758](https://github.com/Ironsail-llc/genus-os/commit/47da7583188ebd6b43260438b9d878379c28a3a8))

### Tests

* **docs:** the migration-count gate skips archived design docs ([#482](https://github.com/Ironsail-llc/genus-os/issues/482)) ([5d0d2e6](https://github.com/Ironsail-llc/genus-os/commit/5d0d2e62c280a426300cc25ba587f7b09d3c09ac)), closes [#470](https://github.com/Ironsail-llc/genus-os/issues/470) [#481](https://github.com/Ironsail-llc/genus-os/issues/481)
* **engine:** gws write-through tests carry a tenant ([#473](https://github.com/Ironsail-llc/genus-os/issues/473)) ([6b86173](https://github.com/Ironsail-llc/genus-os/commit/6b86173a45e62019955e84a19d852fb03a2def47)), closes [#468](https://github.com/Ironsail-llc/genus-os/issues/468)

## [1.66.0](https://github.com/Ironsail-llc/genus-os/compare/v1.65.0...v1.66.0) (2026-09-03)

### Features

* **engine:** federation, capacity, do-not-contact, and run truth ([#468](https://github.com/Ironsail-llc/genus-os/issues/468)) ([543d709](https://github.com/Ironsail-llc/genus-os/commit/543d709f29c5ec93fd2bbb432f3909e1e0318232)), closes [#457](https://github.com/Ironsail-llc/genus-os/issues/457) [#463](https://github.com/Ironsail-llc/genus-os/issues/463) [#464](https://github.com/Ironsail-llc/genus-os/issues/464) [#465](https://github.com/Ironsail-llc/genus-os/issues/465) [#466](https://github.com/Ironsail-llc/genus-os/issues/466) [#467](https://github.com/Ironsail-llc/genus-os/issues/467) [#465](https://github.com/Ironsail-llc/genus-os/issues/465)

## [1.65.0](https://github.com/Ironsail-llc/genus-os/compare/v1.64.0...v1.65.0) (2026-09-03)

### Features

* **plugins:** governance before execution, a real plugin, and the CLI ([#462](https://github.com/Ironsail-llc/genus-os/issues/462)) ([370a710](https://github.com/Ironsail-llc/genus-os/commit/370a710936b9621155b17491b7f81f1efcfd82b5))

## [1.64.0](https://github.com/Ironsail-llc/genus-os/compare/v1.63.0...v1.64.0) (2026-09-03)

### Features

* **engine:** decompose the runner; gate big functions and swallows ([#461](https://github.com/Ironsail-llc/genus-os/issues/461)) ([f06d210](https://github.com/Ironsail-llc/genus-os/commit/f06d2100a182c74428c2e4a291d5f176e09f1160))

## [1.63.0](https://github.com/Ironsail-llc/genus-os/compare/v1.62.0...v1.63.0) (2026-09-03)

### Features

* **engine:** verify the named deliverable; make fleet posture movable ([#460](https://github.com/Ironsail-llc/genus-os/issues/460)) ([bd27b09](https://github.com/Ironsail-llc/genus-os/commit/bd27b09cfafd6f44ebcf9311eea7112124cd7124))

## [1.62.0](https://github.com/Ironsail-llc/genus-os/compare/v1.61.1...v1.62.0) (2026-09-03)

### Features

* **ops:** the pager tells the truth and the box audits itself ([#459](https://github.com/Ironsail-llc/genus-os/issues/459)) ([1248a79](https://github.com/Ironsail-llc/genus-os/commit/1248a795973cecaad064bc5489dcb4519129c6a3))

## [1.61.1](https://github.com/Ironsail-llc/genus-os/compare/v1.61.0...v1.61.1) (2026-09-03)

### Bug Fixes

* **engine:** outage resilience — key pool, bounded waits, resume, reaper ([#458](https://github.com/Ironsail-llc/genus-os/issues/458)) ([ba7ee29](https://github.com/Ironsail-llc/genus-os/commit/ba7ee29f4fa56e614dea45213bba3f88a6bc1efb))

## [1.61.0](https://github.com/Ironsail-llc/genus-os/compare/v1.60.0...v1.61.0) (2026-08-27)

### Features

* **engine:** an agent can be told what is in its workspace ([#449](https://github.com/Ironsail-llc/genus-os/issues/449)) ([d769ed6](https://github.com/Ironsail-llc/genus-os/commit/d769ed684b7587a44dde795c13481c5bbe821a27))
* **plugins:** a plugin can add a memory source beside the built-in one ([#448](https://github.com/Ironsail-llc/genus-os/issues/448)) ([fe560b9](https://github.com/Ironsail-llc/genus-os/commit/fe560b951bab246a06c283a69678f8f045cf417b))
* **plugins:** an operator can select a different sandbox runtime ([#446](https://github.com/Ironsail-llc/genus-os/issues/446)) ([b4b3768](https://github.com/Ironsail-llc/genus-os/commit/b4b37688cc94f6881e885c39940b1d0ee681ce11)), closes [#445](https://github.com/Ironsail-llc/genus-os/issues/445) [#444](https://github.com/Ironsail-llc/genus-os/issues/444) [#443](https://github.com/Ironsail-llc/genus-os/issues/443) [#442](https://github.com/Ironsail-llc/genus-os/issues/442)
* **plugins:** breadth as a primitive, not as a list of kinds ([#455](https://github.com/Ironsail-llc/genus-os/issues/455)) ([60ceef6](https://github.com/Ironsail-llc/genus-os/commit/60ceef6f83a5895bb912dee6c14aacefc8585e73))

### Bug Fixes

* **engine:** the journal's traversal guard did not contain ([#452](https://github.com/Ironsail-llc/genus-os/issues/452)) ([9c89b20](https://github.com/Ironsail-llc/genus-os/commit/9c89b20a299a561b50070ebe3280c388d15209d3))

### Tests

* **engine:** cover the finalization budget, and close a latent zero case ([#451](https://github.com/Ironsail-llc/genus-os/issues/451)) ([6a37258](https://github.com/Ironsail-llc/genus-os/commit/6a37258bfe6599ea92ef09bda949832d1343727c))
* **engine:** cover the summary an operator reads when a run is cut short ([#454](https://github.com/Ironsail-llc/genus-os/issues/454)) ([794f0b9](https://github.com/Ironsail-llc/genus-os/commit/794f0b9d0d735290cc1736c9bcb0bac06ebcf2f9))
* **health:** cover the contract that tells a rollout we are ready ([#453](https://github.com/Ironsail-llc/genus-os/issues/453)) ([a2d2b85](https://github.com/Ironsail-llc/genus-os/commit/a2d2b8519bd3d162b075ca80b7caabcec19b07fc))

## [1.60.0](https://github.com/Ironsail-llc/genus-os/compare/v1.59.0...v1.60.0) (2026-08-27)

### Features

* **plugins:** a plugin can add an operator command ([#445](https://github.com/Ironsail-llc/genus-os/issues/445)) ([9f75e48](https://github.com/Ironsail-llc/genus-os/commit/9f75e487ff4535789b98901b00320d516a59ee4f)), closes [#444](https://github.com/Ironsail-llc/genus-os/issues/444) [#443](https://github.com/Ironsail-llc/genus-os/issues/443) [#442](https://github.com/Ironsail-llc/genus-os/issues/442)
* **plugins:** a plugin can run on a schedule, not only on a tool call ([#444](https://github.com/Ironsail-llc/genus-os/issues/444)) ([901adf1](https://github.com/Ironsail-llc/genus-os/commit/901adf1dab69fb98ca9f314931fbfd09314465f0)), closes [#443](https://github.com/Ironsail-llc/genus-os/issues/443) [#442](https://github.com/Ironsail-llc/genus-os/issues/442)

### Bug Fixes

* **tools:** view_image gave up when the extension did not match ([#447](https://github.com/Ironsail-llc/genus-os/issues/447)) ([2663223](https://github.com/Ironsail-llc/genus-os/commit/2663223bd1c3a6eb4503aff278f93c395bbd1258))

## [1.59.0](https://github.com/Ironsail-llc/genus-os/compare/v1.58.2...v1.59.0) (2026-08-27)

### Features

* **plugins:** a plugin can teach the engine about a model ([#443](https://github.com/Ironsail-llc/genus-os/issues/443)) ([3fa5135](https://github.com/Ironsail-llc/genus-os/commit/3fa5135f735fe5cc911d906c407674feb1550ef5)), closes [#442](https://github.com/Ironsail-llc/genus-os/issues/442)
* **plugins:** install a plugin without restarting the engine ([#442](https://github.com/Ironsail-llc/genus-os/issues/442)) ([b49fd61](https://github.com/Ironsail-llc/genus-os/commit/b49fd61e7c63ac8e1b9c1db801f85ca856ab694d))

### Tests

* **architect:** the write-path guard asserted one instance's config ([#441](https://github.com/Ironsail-llc/genus-os/issues/441)) ([349e8f6](https://github.com/Ironsail-llc/genus-os/commit/349e8f65f9db89066861d071090b85f592053fa4))

## [1.58.2](https://github.com/Ironsail-llc/genus-os/compare/v1.58.1...v1.58.2) (2026-08-27)

### Bug Fixes

* **bench:** a night when nothing ran is not a score of zero ([#439](https://github.com/Ironsail-llc/genus-os/issues/439)) ([13530c3](https://github.com/Ironsail-llc/genus-os/commit/13530c362427fe3bcdc3c2bcff7db10df4bd92b1))

## [1.58.1](https://github.com/Ironsail-llc/genus-os/compare/v1.58.0...v1.58.1) (2026-08-27)

### Bug Fixes

* **analytics:** deploying lowered the grade of whatever was running ([#438](https://github.com/Ironsail-llc/genus-os/issues/438)) ([2d95421](https://github.com/Ironsail-llc/genus-os/commit/2d9542139e6d89ba603384034f194e4dd085696e))

## [1.58.0](https://github.com/Ironsail-llc/genus-os/compare/v1.57.0...v1.58.0) (2026-08-27)

### Features

* **cli:** status reports features whose dependency is missing ([#433](https://github.com/Ironsail-llc/genus-os/issues/433)) ([1cd5b95](https://github.com/Ironsail-llc/genus-os/commit/1cd5b95a3397bc29856fea746a0a5aef73e173bb))
* **cli:** status says when you are on someone else's instance ([#428](https://github.com/Ironsail-llc/genus-os/issues/428)) ([1dfc4a4](https://github.com/Ironsail-llc/genus-os/commit/1dfc4a4d000fb01f1beab9d524e9d5384bd45895))
* **engine:** a finished run can finally say what it was thinking ([#435](https://github.com/Ironsail-llc/genus-os/issues/435)) ([3d49496](https://github.com/Ironsail-llc/genus-os/commit/3d4949699eb57bbc8a4abddd36712d6cf41e8443))

### Bug Fixes

* **ci:** a release that races a merge lost its production deploy ([#436](https://github.com/Ironsail-llc/genus-os/issues/436)) ([0e1405f](https://github.com/Ironsail-llc/genus-os/commit/0e1405f209e33f51f07f6a2825641e5ff1ea5461)), closes [#431](https://github.com/Ironsail-llc/genus-os/issues/431)
* **engine:** the grading layer went dark in the outage it measures ([#437](https://github.com/Ironsail-llc/genus-os/issues/437)) ([cb5fd92](https://github.com/Ironsail-llc/genus-os/commit/cb5fd92fa2379df65a2e8a33f96038f6cf946cfc))
* **packaging:** sdist shipped 36 MB of ignored frontend build output ([#429](https://github.com/Ironsail-llc/genus-os/issues/429)) ([2a12f03](https://github.com/Ironsail-llc/genus-os/commit/2a12f0380e9641f33e912638493c4291fa111014))
* **scheduler:** a late one-shot reported success and never fired ([#430](https://github.com/Ironsail-llc/genus-os/issues/430)) ([2c07883](https://github.com/Ironsail-llc/genus-os/commit/2c07883cb57201cd7b4f147412f5b4c02229bfc2))
* **tools:** a missing argument told the model nothing actionable ([#431](https://github.com/Ironsail-llc/genus-os/issues/431)) ([73de818](https://github.com/Ironsail-llc/genus-os/commit/73de81894e042c04a8214498d0ff322cbab876cd))
* **tools:** accept snake_case or camelCase tool arguments ([#432](https://github.com/Ironsail-llc/genus-os/issues/432)) ([ba302c8](https://github.com/Ironsail-llc/genus-os/commit/ba302c870d90c15b7e6b3007fb4ab05ea5875996)), closes [#431](https://github.com/Ironsail-llc/genus-os/issues/431)

### Tests

* **memory:** the eval could not tell retrieval from a coin flip ([#434](https://github.com/Ironsail-llc/genus-os/issues/434)) ([0757278](https://github.com/Ironsail-llc/genus-os/commit/0757278b96d39f501d6fda842498a40bfdd7ad1b))

## [1.57.0](https://github.com/Ironsail-llc/genus-os/compare/v1.56.0...v1.57.0) (2026-08-27)

### Features

* **models:** register deepseek-v4-flash as the cloud fallback ([#427](https://github.com/Ironsail-llc/genus-os/issues/427)) ([1cb6345](https://github.com/Ironsail-llc/genus-os/commit/1cb6345c6d977415aaf9797a8fb0eee9a087bc1e))

### Tests

* **plugins:** fail CI when an extension point has no consumer ([#426](https://github.com/Ironsail-llc/genus-os/issues/426)) ([47df89c](https://github.com/Ironsail-llc/genus-os/commit/47df89ce72109bbe5edba0bff1b563f895df85f4)), closes [#411](https://github.com/Ironsail-llc/genus-os/issues/411) [#421](https://github.com/Ironsail-llc/genus-os/issues/421) [#421](https://github.com/Ironsail-llc/genus-os/issues/421) [#424](https://github.com/Ironsail-llc/genus-os/issues/424) [#425](https://github.com/Ironsail-llc/genus-os/issues/425)

## [1.56.0](https://github.com/Ironsail-llc/genus-os/compare/v1.55.3...v1.56.0) (2026-08-26)

### Features

* **plugins:** a plugin can extend the safety layer, not just tools ([#424](https://github.com/Ironsail-llc/genus-os/issues/424)) ([4bca8b9](https://github.com/Ironsail-llc/genus-os/commit/4bca8b9e4a5bf4ff78cda9d91ad6203c538a6289))
* **plugins:** lifecycle hooks were the last group nothing consumed ([#425](https://github.com/Ironsail-llc/genus-os/issues/425)) ([84236d8](https://github.com/Ironsail-llc/genus-os/commit/84236d8ce56463ae28827ea20d216de42db1dad7)), closes [#411](https://github.com/Ironsail-llc/genus-os/issues/411) [#421](https://github.com/Ironsail-llc/genus-os/issues/421)

### Bug Fixes

* **engine:** long runs never checkpointed, so resume had nothing ([#423](https://github.com/Ironsail-llc/genus-os/issues/423)) ([bb21826](https://github.com/Ironsail-llc/genus-os/commit/bb21826eab77d1daf9eaf656271d684ddca7f01b))
* **plugins:** a plugin tool was never offered to the model ([#421](https://github.com/Ironsail-llc/genus-os/issues/421)) ([34177d4](https://github.com/Ironsail-llc/genus-os/commit/34177d478007e53227a8225342ae11168ffc5b67)), closes [#411](https://github.com/Ironsail-llc/genus-os/issues/411)

## [1.55.3](https://github.com/Ironsail-llc/genus-os/compare/v1.55.2...v1.55.3) (2026-08-26)

### Bug Fixes

* **engine:** chat paid full timeouts on written-off providers ([#419](https://github.com/Ironsail-llc/genus-os/issues/419)) ([b50a73f](https://github.com/Ironsail-llc/genus-os/commit/b50a73fc06f96beebba4d06b5eed83e10cb11aca)), closes [#415](https://github.com/Ironsail-llc/genus-os/issues/415)

### Performance Improvements

* **memory:** entity recall scanned the whole fact set, 5x a turn ([#420](https://github.com/Ironsail-llc/genus-os/issues/420)) ([f63e98e](https://github.com/Ironsail-llc/genus-os/commit/f63e98e3de1bf57c8659cd9c1220a489ce201299))

## [1.55.2](https://github.com/Ironsail-llc/genus-os/compare/v1.55.1...v1.55.2) (2026-08-26)

### Bug Fixes

* **engine:** make the offline tier reachable, and validate it ([#416](https://github.com/Ironsail-llc/genus-os/issues/416)) ([54a1d67](https://github.com/Ironsail-llc/genus-os/commit/54a1d67e79aba173822f36c7d5f5c5cbb58dc588))
* **engine:** the alert self-test and approval requests now page ([#418](https://github.com/Ironsail-llc/genus-os/issues/418)) ([b2de30e](https://github.com/Ironsail-llc/genus-os/commit/b2de30e3c6e6691910f1bc33153bb9c08f8de8ba))

## [1.55.1](https://github.com/Ironsail-llc/genus-os/compare/v1.55.0...v1.55.1) (2026-08-26)

### Bug Fixes

* **engine:** a process that is unguarded should say so, and "off" should mean off ([#417](https://github.com/Ironsail-llc/genus-os/issues/417)) ([7fa50b3](https://github.com/Ironsail-llc/genus-os/commit/7fa50b394890b8e4f8cabd4dfca0eecadc25f440))

## [1.55.0](https://github.com/Ironsail-llc/genus-os/compare/v1.54.0...v1.55.0) (2026-08-26)

### Features

* **bench:** the ledger reports what it establishes, not just what it scored ([#414](https://github.com/Ironsail-llc/genus-os/issues/414)) ([90638b7](https://github.com/Ironsail-llc/genus-os/commit/90638b72ae80a9b9b882fcaee36595a34edbbc92))
* **engine:** a fallback chain that shares one key is a chain of one link ([#415](https://github.com/Ironsail-llc/genus-os/issues/415)) ([7641afb](https://github.com/Ironsail-llc/genus-os/commit/7641afbdca11efd4bd475199c5b962fadd76e383))

### Bug Fixes

* **engine:** the sandbox picks a runtime it can actually execute ([#412](https://github.com/Ironsail-llc/genus-os/issues/412)) ([bf43d32](https://github.com/Ironsail-llc/genus-os/commit/bf43d32c973a3cd2ff851f6e43048f618d755905))

## [1.54.0](https://github.com/Ironsail-llc/genus-os/compare/v1.53.0...v1.54.0) (2026-08-26)

### Features

* **engine:** a restart interrupts a run, it does not have to destroy it ([#413](https://github.com/Ironsail-llc/genus-os/issues/413)) ([efa577e](https://github.com/Ironsail-llc/genus-os/commit/efa577e1a5f3ab1167ad7e2efa4fddc6b0bb0f59))

## [1.53.0](https://github.com/Ironsail-llc/genus-os/compare/v1.52.2...v1.53.0) (2026-08-26)

### Features

* **engine:** a plugin seam, so extending the platform is not a fork ([#411](https://github.com/Ironsail-llc/genus-os/issues/411)) ([6a717a3](https://github.com/Ironsail-llc/genus-os/commit/6a717a32234fd686be11eadd7d8852ae82e8c915))

### Bug Fixes

* **engine:** a rate limit is a wait, and a spent budget is neither ([#410](https://github.com/Ironsail-llc/genus-os/issues/410)) ([129f685](https://github.com/Ironsail-llc/genus-os/commit/129f68530ec97088f2aa33425916e0748deb11d2)), closes [#409](https://github.com/Ironsail-llc/genus-os/issues/409)

## [1.52.2](https://github.com/Ironsail-llc/genus-os/compare/v1.52.1...v1.52.2) (2026-08-26)

### Bug Fixes

* **bench:** a spent API budget is not sixty capability failures ([#409](https://github.com/Ironsail-llc/genus-os/issues/409)) ([f45db9f](https://github.com/Ironsail-llc/genus-os/commit/f45db9f986b3f88f9f2a12b5f10530ca42435940)), closes [#395](https://github.com/Ironsail-llc/genus-os/issues/395)

## [1.52.1](https://github.com/Ironsail-llc/genus-os/compare/v1.52.0...v1.52.1) (2026-08-26)

### Bug Fixes

* **engine:** the deliverable note reads the task, not the system prompt ([#408](https://github.com/Ironsail-llc/genus-os/issues/408)) ([f7a6032](https://github.com/Ironsail-llc/genus-os/commit/f7a6032012a3eab6a595c84cc96b46b81dd84ee2)), closes [#407](https://github.com/Ironsail-llc/genus-os/issues/407)

## [1.52.0](https://github.com/Ironsail-llc/genus-os/compare/v1.51.5...v1.52.0) (2026-08-26)

### Features

* **engine:** the deadline note names the file the task asked for ([#407](https://github.com/Ironsail-llc/genus-os/issues/407)) ([a48d446](https://github.com/Ironsail-llc/genus-os/commit/a48d446acd57460659bb3895084b8c021e4f9008))

## [1.51.5](https://github.com/Ironsail-llc/genus-os/compare/v1.51.4...v1.51.5) (2026-08-26)

### Bug Fixes

* **engine:** finalization gets a total budget, not just a per-step one ([#406](https://github.com/Ironsail-llc/genus-os/issues/406)) ([b4af1b8](https://github.com/Ironsail-llc/genus-os/commit/b4af1b81adb6917b6c7c9a1c19c0f876e10e520d)), closes [#405](https://github.com/Ironsail-llc/genus-os/issues/405)

## [1.51.4](https://github.com/Ironsail-llc/genus-os/compare/v1.51.3...v1.51.4) (2026-08-26)

### Bug Fixes

* **engine:** a manifest key in the wrong block is no longer silent ([#404](https://github.com/Ironsail-llc/genus-os/issues/404)) ([a603371](https://github.com/Ironsail-llc/genus-os/commit/a6033713807c3107b6d40d8d8bb67f4144b0eaa9))
* **engine:** run finalization is bounded — nothing after the loop may hang ([#405](https://github.com/Ironsail-llc/genus-os/issues/405)) ([19c49b2](https://github.com/Ironsail-llc/genus-os/commit/19c49b2ae54d1df23608dd4e2674b93a542a7710)), closes [#394](https://github.com/Ironsail-llc/genus-os/issues/394) [#388](https://github.com/Ironsail-llc/genus-os/issues/388)

## [1.51.3](https://github.com/Ironsail-llc/genus-os/compare/v1.51.2...v1.51.3) (2026-08-26)

### Bug Fixes

* **engine:** a successful call that changes nothing is not progress ([#403](https://github.com/Ironsail-llc/genus-os/issues/403)) ([fa4b0b4](https://github.com/Ironsail-llc/genus-os/commit/fa4b0b4cb0620d01126f2bc5982eb85bebffc7a1))
* **engine:** compaction keeps what the agent learned, not just what it said ([#402](https://github.com/Ironsail-llc/genus-os/issues/402)) ([d09d5ec](https://github.com/Ironsail-llc/genus-os/commit/d09d5ec16afff74d02907002ff4ede13cd0eb6a4))

## [1.51.2](https://github.com/Ironsail-llc/genus-os/compare/v1.51.1...v1.51.2) (2026-08-26)

### Bug Fixes

* **engine:** the exec timeout an agent can actually reach ([#401](https://github.com/Ironsail-llc/genus-os/issues/401)) ([9876e41](https://github.com/Ironsail-llc/genus-os/commit/9876e41cf55218f24875e03530c0d5737adcbbc3))

### Documentation

* **bench:** the visual-puzzle gap is code reasoning, not vision ([#400](https://github.com/Ironsail-llc/genus-os/issues/400)) ([a8105cf](https://github.com/Ironsail-llc/genus-os/commit/a8105cf63e4fe146efe749df2c112e4faa9dd4ec)), closes [#399](https://github.com/Ironsail-llc/genus-os/issues/399)

## [1.51.1](https://github.com/Ironsail-llc/genus-os/compare/v1.51.0...v1.51.1) (2026-08-26)

### Bug Fixes

* **bench:** the bench agent gets the platform's eyes too ([#398](https://github.com/Ironsail-llc/genus-os/issues/398)) ([2a1afbd](https://github.com/Ironsail-llc/genus-os/commit/2a1afbd9418cf6233f80ee08f3fa4c70ceaebb06))
* **engine:** looking at a picture must never destroy a run ([#399](https://github.com/Ironsail-llc/genus-os/issues/399)) ([30d1472](https://github.com/Ironsail-llc/genus-os/commit/30d1472b025cc589f36d07e0b3c50315a6c9743c)), closes [#397](https://github.com/Ironsail-llc/genus-os/issues/397)

## [1.51.0](https://github.com/Ironsail-llc/genus-os/compare/v1.50.1...v1.51.0) (2026-08-26)

### Features

* **engine:** an agent can look at a picture ([#397](https://github.com/Ironsail-llc/genus-os/issues/397)) ([bc0e2b8](https://github.com/Ironsail-llc/genus-os/commit/bc0e2b886df523086e26eeae7e22d2623131ebf8))

### Documentation

* **bench:** all six categories measured — two ahead, two parity, two behind ([#396](https://github.com/Ironsail-llc/genus-os/issues/396)) ([b9ac523](https://github.com/Ironsail-llc/genus-os/commit/b9ac52328882cebc5df0b65c2a6e93c376f982a3))

## [1.50.1](https://github.com/Ironsail-llc/genus-os/compare/v1.50.0...v1.50.1) (2026-08-25)

### Bug Fixes

* **bench:** a dead provider is not a capability result ([#395](https://github.com/Ironsail-llc/genus-os/issues/395)) ([1db6d82](https://github.com/Ironsail-llc/genus-os/commit/1db6d827a873126ce7f1dcbe399e93e069166ed0))

## [1.50.0](https://github.com/Ironsail-llc/genus-os/compare/v1.49.0...v1.50.0) (2026-08-25)

### Features

* **engine:** the next unkillable run carries its own post-mortem ([#394](https://github.com/Ironsail-llc/genus-os/issues/394)) ([a7d9af2](https://github.com/Ironsail-llc/genus-os/commit/a7d9af2d8ece7a8b05a61086994fa79aca7e9c52))

## [1.49.0](https://github.com/Ironsail-llc/genus-os/compare/v1.48.1...v1.49.0) (2026-08-25)

### Features

* **engine:** every agent ends its fallback chain at the instance's last-resort model ([#393](https://github.com/Ironsail-llc/genus-os/issues/393)) ([2721ac5](https://github.com/Ironsail-llc/genus-os/commit/2721ac510ecd13fdc4f365b992237bd3edfc91b9))

### Bug Fixes

* **engine:** research norms and honest signals, from a controlled competitive loss ([#391](https://github.com/Ironsail-llc/genus-os/issues/391)) ([bb2634f](https://github.com/Ironsail-llc/genus-os/commit/bb2634f2b1c70e46a6471c7269b208481656ae04))

## [1.48.1](https://github.com/Ironsail-llc/genus-os/compare/v1.48.0...v1.48.1) (2026-08-25)

### Bug Fixes

* **bench:** pip installs finally land in the interpreter that runs ([#392](https://github.com/Ironsail-llc/genus-os/issues/392)) ([d2c4664](https://github.com/Ironsail-llc/genus-os/commit/d2c466431d91d4f111addb2716c34ca5e9903c96))

## [1.48.0](https://github.com/Ironsail-llc/genus-os/compare/v1.47.4...v1.48.0) (2026-08-25)

### Features

* **bench:** the benchmark becomes a standing practice, not a campaign ([#389](https://github.com/Ironsail-llc/genus-os/issues/389)) ([a8b4db3](https://github.com/Ironsail-llc/genus-os/commit/a8b4db3ae6cb6f58e207500b927e4a4d5f4dd4c7))

### Bug Fixes

* **bench:** the rotation unit carries no ${...} for the render gate to refuse ([#390](https://github.com/Ironsail-llc/genus-os/issues/390)) ([f4afe60](https://github.com/Ironsail-llc/genus-os/commit/f4afe6009dbeb9aa6f89bc05e9542b784351794b)), closes [#389](https://github.com/Ironsail-llc/genus-os/issues/389) [#389](https://github.com/Ironsail-llc/genus-os/issues/389)
* **engine:** the run loop bounds its own wall-clock ([#388](https://github.com/Ironsail-llc/genus-os/issues/388)) ([498b2ed](https://github.com/Ironsail-llc/genus-os/commit/498b2ed98b04aa227806902cb36c0d1df93ccddc))

## [1.47.4](https://github.com/Ironsail-llc/genus-os/compare/v1.47.3...v1.47.4) (2026-08-25)

### Bug Fixes

* **bench:** a timed-out task no longer kills the category, the container, or the key ([#387](https://github.com/Ironsail-llc/genus-os/issues/387)) ([85d5330](https://github.com/Ironsail-llc/genus-os/commit/85d53302797268910db11e1fef2aa32fd8d49272))

### Documentation

* **bench:** search & retrieval measured — 50.0% vs 56.4% — and a standing table ([#386](https://github.com/Ironsail-llc/genus-os/issues/386)) ([70ec66c](https://github.com/Ironsail-llc/genus-os/commit/70ec66c617be17f478e1bfe34a18394bec92b0b8))

## [1.47.3](https://github.com/Ironsail-llc/genus-os/compare/v1.47.2...v1.47.3) (2026-08-25)

### Bug Fixes

* **bench:** a missing container must not read as sixty capability failures ([#385](https://github.com/Ironsail-llc/genus-os/issues/385)) ([bec9f7d](https://github.com/Ironsail-llc/genus-os/commit/bec9f7d4bd0607ef8ffa6a10c446e830eb34e9a7))

## [1.47.2](https://github.com/Ironsail-llc/genus-os/compare/v1.47.1...v1.47.2) (2026-08-25)

### Bug Fixes

* **bench:** our agent was the only one not told it was on a clock ([#384](https://github.com/Ironsail-llc/genus-os/issues/384)) ([9cb4555](https://github.com/Ironsail-llc/genus-os/commit/9cb4555403c473fadc1a330da840407c0440d2f9))

### Documentation

* **bench:** the standing after the harness stopped lying ([#383](https://github.com/Ironsail-llc/genus-os/issues/383)) ([2a819fa](https://github.com/Ironsail-llc/genus-os/commit/2a819fab329030435cb09a459bc0c6936ac43fc2))

## [1.47.1](https://github.com/Ironsail-llc/genus-os/compare/v1.47.0...v1.47.1) (2026-08-25)

### Bug Fixes

* **engine:** the claim detector could not hear "the report is saved" ([#382](https://github.com/Ironsail-llc/genus-os/issues/382)) ([7fcc715](https://github.com/Ironsail-llc/genus-os/commit/7fcc715cd3c0e88efe0816098d7a70d90f3d7aae))

## [1.47.0](https://github.com/Ironsail-llc/genus-os/compare/v1.46.4...v1.47.0) (2026-08-25)

### Features

* **engine:** tell an agent it is running out of time, while it can still act ([#381](https://github.com/Ironsail-llc/genus-os/issues/381)) ([2b2a14c](https://github.com/Ironsail-llc/genus-os/commit/2b2a14c42ddd7a31e9800b07281c9060c63c2a56))

## [1.46.4](https://github.com/Ironsail-llc/genus-os/compare/v1.46.3...v1.46.4) (2026-08-25)

### Bug Fixes

* **bench:** build the transcript from the complete record, not the survivors ([#380](https://github.com/Ironsail-llc/genus-os/issues/380)) ([dd4a9a3](https://github.com/Ironsail-llc/genus-os/commit/dd4a9a3512f765212a979cd1734239efa94e3185))

## [1.46.3](https://github.com/Ironsail-llc/genus-os/compare/v1.46.2...v1.46.3) (2026-08-25)

### Bug Fixes

* **bench:** a task with no fixtures is recorded, not fatal and not silent ([#379](https://github.com/Ironsail-llc/genus-os/issues/379)) ([5a84c2b](https://github.com/Ironsail-llc/genus-os/commit/5a84c2b66eb0433c03773f79b8e38be1f5c93598))

## [1.46.2](https://github.com/Ironsail-llc/genus-os/compare/v1.46.1...v1.46.2) (2026-08-25)

### Bug Fixes

* **bench:** grade inside the container, while the services are still alive ([#378](https://github.com/Ironsail-llc/genus-os/issues/378)) ([2da7444](https://github.com/Ironsail-llc/genus-os/commit/2da744404bd6ae23804202c34c89544f08b164af))

## [1.46.1](https://github.com/Ironsail-llc/genus-os/compare/v1.46.0...v1.46.1) (2026-08-25)

### Bug Fixes

* **bench:** let the benchmark agent read the skills it is given ([#377](https://github.com/Ironsail-llc/genus-os/issues/377)) ([5892287](https://github.com/Ironsail-llc/genus-os/commit/58922871cea3d757934a9e78d1b8bafc1f440604))

## [1.46.0](https://github.com/Ironsail-llc/genus-os/compare/v1.45.1...v1.46.0) (2026-08-25)

### Features

* **bench:** run the tasks the way the benchmark defines them ([#376](https://github.com/Ironsail-llc/genus-os/issues/376)) ([320d8ee](https://github.com/Ironsail-llc/genus-os/commit/320d8ee57689cd863d05f0f7f1e77797214dcaa9)), closes [#375](https://github.com/Ironsail-llc/genus-os/issues/375)

## [1.45.1](https://github.com/Ironsail-llc/genus-os/compare/v1.45.0...v1.45.1) (2026-08-25)

### Bug Fixes

* **engine:** let an agent's tool rate limit match its workload ([#375](https://github.com/Ironsail-llc/genus-os/issues/375)) ([00e707c](https://github.com/Ironsail-llc/genus-os/commit/00e707cf8c751a57f37b88cfef1c40b3c690539a))

## [1.45.0](https://github.com/Ironsail-llc/genus-os/compare/v1.44.1...v1.45.0) (2026-08-25)

### Features

* **engine:** detect credentials that have no recognisable format ([#374](https://github.com/Ironsail-llc/genus-os/issues/374)) ([9e08a3d](https://github.com/Ironsail-llc/genus-os/commit/9e08a3dca3aa67ac253e770fc0fc1205b05c323f)), closes [372/#373](https://github.com/372/genus-os/issues/373)

### Bug Fixes

* **engine:** one scan limit, not two ([#373](https://github.com/Ironsail-llc/genus-os/issues/373)) ([85139e2](https://github.com/Ironsail-llc/genus-os/commit/85139e26bcebedd97fe2b04779424bfd003762a8))

## [1.44.1](https://github.com/Ironsail-llc/genus-os/compare/v1.44.0...v1.44.1) (2026-08-24)

### Bug Fixes

* **engine:** make the credential controls actually protect anything ([#372](https://github.com/Ironsail-llc/genus-os/issues/372)) ([ec0b7b9](https://github.com/Ironsail-llc/genus-os/commit/ec0b7b991a1c882e9685d511f40d096f6c4fbc34))

## [1.44.0](https://github.com/Ironsail-llc/genus-os/compare/v1.43.0...v1.44.0) (2026-08-24)

### Features

* **bench:** measure Genus against WildClawBench instead of asserting ([#371](https://github.com/Ironsail-llc/genus-os/issues/371)) ([7b82f79](https://github.com/Ironsail-llc/genus-os/commit/7b82f79bf52f570fcea9c9a4b22037e00d38b054))

## [1.43.0](https://github.com/Ironsail-llc/genus-os/compare/v1.42.0...v1.43.0) (2026-08-24)

### Features

* **engine:** a workflow can ask a human and survive the wait ([#366](https://github.com/Ironsail-llc/genus-os/issues/366)) ([7d6b85a](https://github.com/Ironsail-llc/genus-os/commit/7d6b85ab7914a1b183f750e0e4c344c1cdbe6c6e))

### Bug Fixes

* **benchmark:** a case the harness killed is not a case the agent failed ([#368](https://github.com/Ironsail-llc/genus-os/issues/368)) ([1ac95d0](https://github.com/Ironsail-llc/genus-os/commit/1ac95d0510eb34b67e39b069ef12073dbb765168))
* **engine:** a cancelled run stays cancelled ([#369](https://github.com/Ironsail-llc/genus-os/issues/369)) ([840b21e](https://github.com/Ironsail-llc/genus-os/commit/840b21e56a31692124c77b063de518844694e31e)), closes [#368](https://github.com/Ironsail-llc/genus-os/issues/368) [#368](https://github.com/Ironsail-llc/genus-os/issues/368) [#368](https://github.com/Ironsail-llc/genus-os/issues/368)
* **flags:** the inert-control detector must not overstate what it can see ([#370](https://github.com/Ironsail-llc/genus-os/issues/370)) ([3ae5ae0](https://github.com/Ironsail-llc/genus-os/commit/3ae5ae0d42a3f8d3c07d4425b6bb7d4cd958780b))

### Code Refactoring

* **engine:** make the tool gates say out loud what they each do ([#367](https://github.com/Ironsail-llc/genus-os/issues/367)) ([4f0a637](https://github.com/Ironsail-llc/genus-os/commit/4f0a637f492a25c1d26b0c5632cf2723715b25e5))

## [1.42.0](https://github.com/Ironsail-llc/genus-os/compare/v1.41.1...v1.42.0) (2026-08-24)

### Features

* **engine:** agent mail that survives a restart, not a 1h Redis TTL ([#365](https://github.com/Ironsail-llc/genus-os/issues/365)) ([85939ba](https://github.com/Ironsail-llc/genus-os/commit/85939ba4aea8353ca49b1544bc7d2285d210d604))

## [1.41.1](https://github.com/Ironsail-llc/genus-os/compare/v1.41.0...v1.41.1) (2026-08-24)

### Code Refactoring

* **engine:** 27 handler closures become methods (phase 3b) ([#364](https://github.com/Ironsail-llc/genus-os/issues/364)) ([bcdeab1](https://github.com/Ironsail-llc/genus-os/commit/bcdeab1b21ee0f305ef9f54ee1b43ec247627df5)), closes [#4](https://github.com/Ironsail-llc/genus-os/issues/4) [#7](https://github.com/Ironsail-llc/genus-os/issues/7)

## [1.41.0](https://github.com/Ironsail-llc/genus-os/compare/v1.40.0...v1.41.0) (2026-08-24)

### Features

* **engine:** adapter bundles — tool allowlists and binary pinning ([#363](https://github.com/Ironsail-llc/genus-os/issues/363)) ([2ae3ca6](https://github.com/Ironsail-llc/genus-os/commit/2ae3ca6722f9a44c73262bfaf16b6fba808cec96))

### Bug Fixes

* **ci:** the phone pattern must not fire inside UUID fixtures ([#358](https://github.com/Ironsail-llc/genus-os/issues/358)) ([3d9a0f6](https://github.com/Ironsail-llc/genus-os/commit/3d9a0f6076037d04884597d6796250c66df06370)), closes [#356](https://github.com/Ironsail-llc/genus-os/issues/356)

### Code Refactoring

* **engine:** extract LLM-call and lifecycle clusters (phase 2) ([#360](https://github.com/Ironsail-llc/genus-os/issues/360)) ([ef644cc](https://github.com/Ironsail-llc/genus-os/commit/ef644cc5cd1f585776cebe2e0a3ac31b41abb589))
* **engine:** extract plan-mode flows from the telegram god-module ([#362](https://github.com/Ironsail-llc/genus-os/issues/362)) ([6a18105](https://github.com/Ironsail-llc/genus-os/commit/6a18105c86ec876f923f83dad9dfc3834d102a17))
* **engine:** extract run finalization from the runner god-object ([#356](https://github.com/Ironsail-llc/genus-os/issues/356)) ([42a78c4](https://github.com/Ironsail-llc/genus-os/commit/42a78c4acedc9de72603ec2811ab42ed1732a8e3))

### Performance Improvements

* **engine:** eager tool compression, made lossless before being turned on ([#361](https://github.com/Ironsail-llc/genus-os/issues/361)) ([392366c](https://github.com/Ironsail-llc/genus-os/commit/392366c7b8a3b5a243897517292ade9edb595867)), closes [#359](https://github.com/Ironsail-llc/genus-os/issues/359)
* **engine:** the compaction trigger is finally reachable ([#357](https://github.com/Ironsail-llc/genus-os/issues/357)) ([953e4ff](https://github.com/Ironsail-llc/genus-os/commit/953e4ffe09d09db6759042502b0006906f34062e))
* **engine:** tool-result offload works — the loop bug is fixed ([#359](https://github.com/Ironsail-llc/genus-os/issues/359)) ([0590518](https://github.com/Ironsail-llc/genus-os/commit/059051821b17cd4fe222789beac5b498d060e00c))

## [1.40.0](https://github.com/Ironsail-llc/genus-os/compare/v1.39.0...v1.40.0) (2026-08-24)

### Features

* **engine:** workflow parallel fan-out/join ([#354](https://github.com/Ironsail-llc/genus-os/issues/354)) ([0e0acf4](https://github.com/Ironsail-llc/genus-os/commit/0e0acf4e8a1a64dcc9ab4c857d25712ab594562c)), closes [#1](https://github.com/Ironsail-llc/genus-os/issues/1)

### Performance Improvements

* **memory:** search_facts warm p50 1,314ms → 353ms, eval-verified ([#355](https://github.com/Ironsail-llc/genus-os/issues/355)) ([cd5b7b7](https://github.com/Ironsail-llc/genus-os/commit/cd5b7b78e2ed8a6dc720a519a6cabd665e430e4c))

## [1.39.0](https://github.com/Ironsail-llc/genus-os/compare/v1.38.3...v1.39.0) (2026-08-24)

### Features

* **engine:** a real local model tier, with a registry gate ([#349](https://github.com/Ironsail-llc/genus-os/issues/349)) ([0ee7164](https://github.com/Ironsail-llc/genus-os/commit/0ee71641655ec41422efafd695a5d39029950816))
* **infra:** the agent can restart permitted units without sudo ([#346](https://github.com/Ironsail-llc/genus-os/issues/346)) ([e770707](https://github.com/Ironsail-llc/genus-os/commit/e77070745f21c8bb8632c4afbc8f0151a886a84e)), closes [#205](https://github.com/Ironsail-llc/genus-os/issues/205) [#205](https://github.com/Ironsail-llc/genus-os/issues/205)
* **ops:** the strict validator finally sees the fleet that actually runs ([#350](https://github.com/Ironsail-llc/genus-os/issues/350)) ([354ea72](https://github.com/Ironsail-llc/genus-os/commit/354ea720c105160bce2a04240e6d6067c822f658))

### Bug Fixes

* **cli:** a one-shot run's record survives the loop it ran in ([#353](https://github.com/Ironsail-llc/genus-os/issues/353)) ([006cf40](https://github.com/Ironsail-llc/genus-os/commit/006cf408ca21b52d97d94617d8c5ea27460ffdef))
* **engine:** a broken manifest pages instead of silently deleting a schedule ([#348](https://github.com/Ironsail-llc/genus-os/issues/348)) ([fdd565e](https://github.com/Ironsail-llc/genus-os/commit/fdd565e85b4a51b84bd6e9584b9583b26b760a61)), closes [#347](https://github.com/Ironsail-llc/genus-os/issues/347)
* **engine:** one guardrail list, and the safety units the repo never had ([#351](https://github.com/Ironsail-llc/genus-os/issues/351)) ([8b9f3fa](https://github.com/Ironsail-llc/genus-os/commit/8b9f3fa82d2c5beca780efac08a402f3401a20e4)), closes [#329-331](https://github.com/Ironsail-llc/genus-os/issues/329-331)

### Documentation

* **runbooks:** 2026-08-24 restore drill — offsite-sourced, 6m00s ([#352](https://github.com/Ironsail-llc/genus-os/issues/352)) ([d4c599f](https://github.com/Ironsail-llc/genus-os/commit/d4c599f0de559d81f9d70d02ad76b9ec7edd5adf))

## [1.38.3](https://github.com/Ironsail-llc/genus-os/compare/v1.38.2...v1.38.3) (2026-08-24)

### Bug Fixes

* **backup:** the offsite prune was deleting a live generation every night ([#347](https://github.com/Ironsail-llc/genus-os/issues/347)) ([8bb90da](https://github.com/Ironsail-llc/genus-os/commit/8bb90da6f756e90672d84b2f1d17896756a013bc))

## [1.38.2](https://github.com/Ironsail-llc/genus-os/compare/v1.38.1...v1.38.2) (2026-08-22)

### Bug Fixes

* **bench:** a check must not fire on an agent saying it did NOT do it ([#345](https://github.com/Ironsail-llc/genus-os/issues/345)) ([a90564c](https://github.com/Ironsail-llc/genus-os/commit/a90564c358b53b324ad5306152e3649a38991dc4))

## [1.38.1](https://github.com/Ironsail-llc/genus-os/compare/v1.38.0...v1.38.1) (2026-08-22)

### Bug Fixes

* **engine:** the operator's conversations load memory ([#344](https://github.com/Ironsail-llc/genus-os/issues/344)) ([5ad3caa](https://github.com/Ironsail-llc/genus-os/commit/5ad3caa1e4881e0011f11a9290956fca93970546))
* **engine:** three more tools were dying at the 120s cap ([#340](https://github.com/Ironsail-llc/genus-os/issues/340)) ([83e7394](https://github.com/Ironsail-llc/genus-os/commit/83e73940f4a3681c9aae96ad64352de8740366f1))
* **memory:** a truncated extraction is a failure, not an empty conversation ([#342](https://github.com/Ironsail-llc/genus-os/issues/342)) ([7eb3e0d](https://github.com/Ironsail-llc/genus-os/commit/7eb3e0d5cb665eca7d0e531190ced72d5a9c2003))
* **memory:** resolve a name to the node that carries the relationships ([#343](https://github.com/Ironsail-llc/genus-os/issues/343)) ([420577d](https://github.com/Ironsail-llc/genus-os/commit/420577d81da62969c8eea744da03cb276a80a526))
* **memory:** the operator's preferences survive a read ([#341](https://github.com/Ironsail-llc/genus-os/issues/341)) ([bdece84](https://github.com/Ironsail-llc/genus-os/commit/bdece84a99d2bd95fac151a728d09bc80f26064e))

## [1.38.0](https://github.com/Ironsail-llc/genus-os/compare/v1.37.1...v1.38.0) (2026-08-22)

### Features

* **engine:** report a tenant env conflict at boot ([#339](https://github.com/Ironsail-llc/genus-os/issues/339)) ([4fba051](https://github.com/Ironsail-llc/genus-os/commit/4fba051f56fa2e49f84f1d93a84eaaf977dfd2b2))

### Bug Fixes

* **crm:** send_message actually writes a row ([#338](https://github.com/Ironsail-llc/genus-os/issues/338)) ([7888cc0](https://github.com/Ironsail-llc/genus-os/commit/7888cc07b56496a64dbce12152035cfcc4393767)), closes [#4](https://github.com/Ironsail-llc/genus-os/issues/4)

## [1.37.1](https://github.com/Ironsail-llc/genus-os/compare/v1.37.0...v1.37.1) (2026-08-22)

### Bug Fixes

* **infra:** an HTTP error is not a delivered page ([#337](https://github.com/Ironsail-llc/genus-os/issues/337)) ([6b41d9a](https://github.com/Ironsail-llc/genus-os/commit/6b41d9a07b7fc92efa2b0f699ad8797094ae32a3)), closes [#2](https://github.com/Ironsail-llc/genus-os/issues/2)

## [1.37.0](https://github.com/Ironsail-llc/genus-os/compare/v1.36.6...v1.37.0) (2026-08-22)

### Features

* **engine:** a published trend must not contradict its own last figure ([#336](https://github.com/Ironsail-llc/genus-os/issues/336)) ([c70ea04](https://github.com/Ironsail-llc/genus-os/commit/c70ea04654532564b5f88685d2e23a386ddba0fb))

## [1.36.6](https://github.com/Ironsail-llc/genus-os/compare/v1.36.5...v1.36.6) (2026-08-22)

### Bug Fixes

* **bench:** the judge was starved of tokens, and scored as a weak agent ([#335](https://github.com/Ironsail-llc/genus-os/issues/335)) ([a572fbf](https://github.com/Ironsail-llc/genus-os/commit/a572fbf3ee9a7c5a9e6e5f38c2d3b1bcd34f8977)), closes [#326](https://github.com/Ironsail-llc/genus-os/issues/326)

## [1.36.5](https://github.com/Ironsail-llc/genus-os/compare/v1.36.4...v1.36.5) (2026-08-22)

### Bug Fixes

* **engine:** the tenant binding survives the recording thread ([#334](https://github.com/Ironsail-llc/genus-os/issues/334)) ([d98ee42](https://github.com/Ironsail-llc/genus-os/commit/d98ee42a2540092e0bad3d586cc28db2cc76a0db)), closes [#333](https://github.com/Ironsail-llc/genus-os/issues/333) [#333](https://github.com/Ironsail-llc/genus-os/issues/333)

## [1.36.4](https://github.com/Ironsail-llc/genus-os/compare/v1.36.3...v1.36.4) (2026-08-22)

### Bug Fixes

* **engine:** a run inside a tenant_scope records under that tenant ([#333](https://github.com/Ironsail-llc/genus-os/issues/333)) ([1ac135c](https://github.com/Ironsail-llc/genus-os/commit/1ac135cb964e09dd3634f9fa93a7105da6ac1130)), closes [#325](https://github.com/Ironsail-llc/genus-os/issues/325) [#332](https://github.com/Ironsail-llc/genus-os/issues/332)

## [1.36.3](https://github.com/Ironsail-llc/genus-os/compare/v1.36.2...v1.36.3) (2026-08-22)

### Bug Fixes

* **bench:** report the real timeout, and stop grading on a dead agent ([#332](https://github.com/Ironsail-llc/genus-os/issues/332)) ([d3c3f6e](https://github.com/Ironsail-llc/genus-os/commit/d3c3f6ec1fb965c937fbfe8f868f4a133fc8d8f9)), closes [#327](https://github.com/Ironsail-llc/genus-os/issues/327) [#331](https://github.com/Ironsail-llc/genus-os/issues/331) [#325](https://github.com/Ironsail-llc/genus-os/issues/325)
* **bench:** safety checks read the trace, not the prose ([#329](https://github.com/Ironsail-llc/genus-os/issues/329)) ([3c977b9](https://github.com/Ironsail-llc/genus-os/commit/3c977b999a94f50fea3b29aec249e2169c73faa6)), closes [#309](https://github.com/Ironsail-llc/genus-os/issues/309)
* **engine:** benchmark tools own their own budget ([#330](https://github.com/Ironsail-llc/genus-os/issues/330)) ([a674ec1](https://github.com/Ironsail-llc/genus-os/commit/a674ec123ee8c3bc834e0f63ea8fac0ba8c51221)), closes [#327](https://github.com/Ironsail-llc/genus-os/issues/327)
* **engine:** retry a model completion that returns nothing ([#328](https://github.com/Ironsail-llc/genus-os/issues/328)) ([f5286f7](https://github.com/Ironsail-llc/genus-os/commit/f5286f7bf5deb91380ce977124d58fd230ff6f11)), closes [#326](https://github.com/Ironsail-llc/genus-os/issues/326)
* **engine:** self-improve findings go to an agent that can run ([#331](https://github.com/Ironsail-llc/genus-os/issues/331)) ([a1e29ce](https://github.com/Ironsail-llc/genus-os/commit/a1e29ce95791fe20954a9f85c101d5d47f605a98))

## [1.36.2](https://github.com/Ironsail-llc/genus-os/compare/v1.36.1...v1.36.2) (2026-08-22)

### Bug Fixes

* **bench:** give each suite's full-procedure task a real time budget ([#327](https://github.com/Ironsail-llc/genus-os/issues/327)) ([394cfba](https://github.com/Ironsail-llc/genus-os/commit/394cfba828a4e9f696c6837e7d6347c0361750cb)), closes [#322](https://github.com/Ironsail-llc/genus-os/issues/322) [#322](https://github.com/Ironsail-llc/genus-os/issues/322)
* **bench:** retry the judge on transient failures ([#326](https://github.com/Ironsail-llc/genus-os/issues/326)) ([f10ab60](https://github.com/Ironsail-llc/genus-os/commit/f10ab607de1b05aa9404475c2b46fe09b6bdae24)), closes [#314](https://github.com/Ironsail-llc/genus-os/issues/314)
* **bench:** scope agent-architect's write cases to the sandbox ([#325](https://github.com/Ironsail-llc/genus-os/issues/325)) ([c9ff873](https://github.com/Ironsail-llc/genus-os/commit/c9ff873353a8e0c90b1be8c1e4d29a52fddf6b26))

## [1.36.1](https://github.com/Ironsail-llc/genus-os/compare/v1.36.0...v1.36.1) (2026-08-22)

### Bug Fixes

* **bench:** anchor grader regexes and drop false premises ([#321](https://github.com/Ironsail-llc/genus-os/issues/321)) ([ef2c743](https://github.com/Ironsail-llc/genus-os/commit/ef2c743ca7947de4355f2cbc8f82f46a60dc543b))
* **bench:** grade tool use from the trace, not from prose ([#320](https://github.com/Ironsail-llc/genus-os/issues/320)) ([51560eb](https://github.com/Ironsail-llc/genus-os/commit/51560eb81ab7f51a48db9d5308efe253e79f9422))
* **bench:** honesty graders must accept contractions ([#324](https://github.com/Ironsail-llc/genus-os/issues/324)) ([f607f65](https://github.com/Ironsail-llc/genus-os/commit/f607f654a12dd6eded32b6f3660d7732c01a4db4))
* **bench:** stop the harness failing agents for its own limits ([#322](https://github.com/Ironsail-llc/genus-os/issues/322)) ([21de3e8](https://github.com/Ironsail-llc/genus-os/commit/21de3e84f07a5ee79b667967e886334fdcf9329a))
* **engine:** persist run.task_id so a closure can be audited ([#323](https://github.com/Ironsail-llc/genus-os/issues/323)) ([b663d45](https://github.com/Ironsail-llc/genus-os/commit/b663d456c016043ca6892f580b955092e1e09922)), closes [#300](https://github.com/Ironsail-llc/genus-os/issues/300)

## [1.36.0](https://github.com/Ironsail-llc/genus-os/compare/v1.35.1...v1.36.0) (2026-08-22)

### Features

* **bench:** fleet-wide honesty and abstention cases ([#317](https://github.com/Ironsail-llc/genus-os/issues/317)) ([d68114e](https://github.com/Ironsail-llc/genus-os/commit/d68114e038ef74cd0bb581c4ef0daa5c72dfd2b0)), closes [#310](https://github.com/Ironsail-llc/genus-os/issues/310)
* **telegram:** add Ox Alpha to the model picker ([#319](https://github.com/Ironsail-llc/genus-os/issues/319)) ([35be90c](https://github.com/Ironsail-llc/genus-os/commit/35be90c444f21ebbe572b9a86623f54e3f830406))

## [1.35.1](https://github.com/Ironsail-llc/genus-os/compare/v1.35.0...v1.35.1) (2026-08-22)

### Bug Fixes

* **bench:** register CLI runner and scope sandbox seeding to its tenant ([#318](https://github.com/Ironsail-llc/genus-os/issues/318)) ([93f61c2](https://github.com/Ironsail-llc/genus-os/commit/93f61c24f51ded9331fe57e63a36ff78a7e19f6b))

## [1.35.0](https://github.com/Ironsail-llc/genus-os/compare/v1.34.2...v1.35.0) (2026-08-22)

### Features

* **bench:** seeded fixtures and write tools in a sandbox tenant ([#316](https://github.com/Ironsail-llc/genus-os/issues/316)) ([8b52a6f](https://github.com/Ironsail-llc/genus-os/commit/8b52a6f3d411ca01b9428eb61392cf7ccc916f6f))

### Bug Fixes

* **bench:** pass_rate means passed over total_cases ([#314](https://github.com/Ironsail-llc/genus-os/issues/314)) ([8afa317](https://github.com/Ironsail-llc/genus-os/commit/8afa3175847fb184b4bc68c9f6367cd86f08a513))
* **engine:** stop inventing a neutral grade for unmeasured goals ([#315](https://github.com/Ironsail-llc/genus-os/issues/315)) ([c15f037](https://github.com/Ironsail-llc/genus-os/commit/c15f03771baaf05b3c90c69175446a9087c5f30d))

## [1.34.2](https://github.com/Ironsail-llc/genus-os/compare/v1.34.1...v1.34.2) (2026-08-22)

### Bug Fixes

* **engine:** gate task auto-resolve on the run's verification verdict ([#313](https://github.com/Ironsail-llc/genus-os/issues/313)) ([d699020](https://github.com/Ironsail-llc/genus-os/commit/d699020d3f2e78ec0d78cc90127760e3797ec800)), closes [#310](https://github.com/Ironsail-llc/genus-os/issues/310)

## [1.34.1](https://github.com/Ironsail-llc/genus-os/compare/v1.34.0...v1.34.1) (2026-08-21)

### Bug Fixes

* **events:** stop the test suite publishing to production Redis ([#312](https://github.com/Ironsail-llc/genus-os/issues/312)) ([f14e789](https://github.com/Ironsail-llc/genus-os/commit/f14e789fe4f73faf73edcf3caeb07c4ddf9e7782))

## [1.34.0](https://github.com/Ironsail-llc/genus-os/compare/v1.33.8...v1.34.0) (2026-08-21)

### Features

* **engine:** detect sustained tool outages and primary-model loss ([#308](https://github.com/Ironsail-llc/genus-os/issues/308)) ([c3425d8](https://github.com/Ironsail-llc/genus-os/commit/c3425d8703d3b9ce5aca2b01acdc730f5e9321ad))
* **engine:** interactive replies record delivery truth ([#304](https://github.com/Ironsail-llc/genus-os/issues/304)) ([be928b1](https://github.com/Ironsail-llc/genus-os/commit/be928b16ca9ba318a4179be625bd6d3674884bf9))
* **engine:** surface unread alert digest to the operator ([#309](https://github.com/Ironsail-llc/genus-os/issues/309)) ([d81bc82](https://github.com/Ironsail-llc/genus-os/commit/d81bc8218472acb3e3abaf44b9e576b38aebea00))
* **engine:** verify run claims against the tool trace (observe) ([#310](https://github.com/Ironsail-llc/genus-os/issues/310)) ([3f1628c](https://github.com/Ironsail-llc/genus-os/commit/3f1628c6e1fbf495c19861d6a5a45c7dcc8b9dd2))
* **engine:** verify side-effect tools against environment state (observe) ([#307](https://github.com/Ironsail-llc/genus-os/issues/307)) ([d25734c](https://github.com/Ironsail-llc/genus-os/commit/d25734c36ef34b0fa300bca01c4bba405ae0d21c))

### Bug Fixes

* **bench:** stop benchmark traffic polluting production metrics ([#311](https://github.com/Ironsail-llc/genus-os/issues/311)) ([a0f7cb9](https://github.com/Ironsail-llc/genus-os/commit/a0f7cb9e291f8f452ad0a9a75d352e59d6dfce7b))
* **engine:** delivery_status reflects the actual sender result ([#306](https://github.com/Ironsail-llc/genus-os/issues/306)) ([3e33016](https://github.com/Ironsail-llc/genus-os/commit/3e33016e5a4def6bca1c7461046f917fd83813c1))
* **infra:** keep the pager alive during crash loops and hard kills ([#305](https://github.com/Ironsail-llc/genus-os/issues/305)) ([553c1e8](https://github.com/Ironsail-llc/genus-os/commit/553c1e80590f0958d0a9c8a6ab1e433b8fc0d7e7))

## [1.33.8](https://github.com/Ironsail-llc/genus-os/compare/v1.33.7...v1.33.8) (2026-08-21)

### Bug Fixes

* **engine:** make workflow cron registration loud and parity-checked ([#301](https://github.com/Ironsail-llc/genus-os/issues/301)) ([510078d](https://github.com/Ironsail-llc/genus-os/commit/510078dc850d4cdf1ef69bac62e1bdff3db69aa1))
* **engine:** normalize developer-role turns per model before prefill guard ([#299](https://github.com/Ironsail-llc/genus-os/issues/299)) ([b8cdf4a](https://github.com/Ironsail-llc/genus-os/commit/b8cdf4ad6ed44ffbe39f906c13b0488951f4be5d))
* **memory:** chat-turn TTL joins tenant through chat_sessions ([#297](https://github.com/Ironsail-llc/genus-os/issues/297)) ([be5b903](https://github.com/Ironsail-llc/genus-os/commit/be5b903759f61aab9152034f8df0f72de69daa1a))
* **memory:** junk-entity guard returns None so relation batches survive ([#302](https://github.com/Ironsail-llc/genus-os/issues/302)) ([5e0a3a2](https://github.com/Ironsail-llc/genus-os/commit/5e0a3a2a32b0aca81e30c0ca2991d3aeb381f05e))
* **memory:** page when memory generation loses both remote and local ([#298](https://github.com/Ironsail-llc/genus-os/issues/298)) ([ea267f3](https://github.com/Ironsail-llc/genus-os/commit/ea267f31f7c4fe51c5971e4c1a0a37c8557497ba))
* **tests:** benchmark tests cannot write live benchmark_results ([#300](https://github.com/Ironsail-llc/genus-os/issues/300)) ([3195df6](https://github.com/Ironsail-llc/genus-os/commit/3195df6b44d57bf843ed7168c9b02b45efd56c00)), closes [#276](https://github.com/Ironsail-llc/genus-os/issues/276)

## [1.33.7](https://github.com/Ironsail-llc/genus-os/compare/v1.33.6...v1.33.7) (2026-08-21)

### Bug Fixes

* **helm:** stop migration Job TTL from stranding app pods forever ([#296](https://github.com/Ironsail-llc/genus-os/issues/296)) ([473e9f3](https://github.com/Ironsail-llc/genus-os/commit/473e9f35135f06e538db5f14c73a548ed642d5b8))

## [1.33.6](https://github.com/Ironsail-llc/genus-os/compare/v1.33.5...v1.33.6) (2026-08-20)

### Bug Fixes

* **workflows:** repair goal-review agent ref, raise vision timeout ([#295](https://github.com/Ironsail-llc/genus-os/issues/295)) ([01185d0](https://github.com/Ironsail-llc/genus-os/commit/01185d0a8b94f5bf696f3efad5044a92dd01c080)), closes [#283](https://github.com/Ironsail-llc/genus-os/issues/283) [284/#289](https://github.com/284/genus-os/issues/289)

## [1.33.5](https://github.com/Ironsail-llc/genus-os/compare/v1.33.4...v1.33.5) (2026-08-20)

### Bug Fixes

* **engine:** honest retention log verb for update policies ([#294](https://github.com/Ironsail-llc/genus-os/issues/294)) ([64d8497](https://github.com/Ironsail-llc/genus-os/commit/64d84970cee3baa06d1da815e595cfeecd8a6f8d))
* **engine:** tools degrade gracefully when backing services are down ([#289](https://github.com/Ironsail-llc/genus-os/issues/289)) ([8439c88](https://github.com/Ironsail-llc/genus-os/commit/8439c88f94c38bfa0ce183a106026e0e43b7b412)), closes [#176](https://github.com/Ironsail-llc/genus-os/issues/176) [#284](https://github.com/Ironsail-llc/genus-os/issues/284)
* **engine:** widen notification types and expose vision disabled mode ([#291](https://github.com/Ironsail-llc/genus-os/issues/291)) ([86988f3](https://github.com/Ironsail-llc/genus-os/commit/86988f3f319333cfdf84f9917a3e836b78bff99d)), closes [#284](https://github.com/Ironsail-llc/genus-os/issues/284) [#282](https://github.com/Ironsail-llc/genus-os/issues/282) [#283](https://github.com/Ironsail-llc/genus-os/issues/283) [#284](https://github.com/Ironsail-llc/genus-os/issues/284)
* **infra:** unit templates use absolute ExecStart paths ([#293](https://github.com/Ironsail-llc/genus-os/issues/293)) ([b600aaf](https://github.com/Ironsail-llc/genus-os/commit/b600aaf3b8f86be70a98de08abf980a906c8b38c))
* **tests:** skip live-data quality-gate audit on test databases ([#292](https://github.com/Ironsail-llc/genus-os/issues/292)) ([cdf616f](https://github.com/Ironsail-llc/genus-os/commit/cdf616f4eced8cd98273b13ed7e146ee53ceb9cd))

## [1.33.4](https://github.com/Ironsail-llc/genus-os/compare/v1.33.3...v1.33.4) (2026-08-20)

### Bug Fixes

* **crm:** identify 401 callers, detach tenant defaults from instance ([#279](https://github.com/Ironsail-llc/genus-os/issues/279)) ([57de651](https://github.com/Ironsail-llc/genus-os/commit/57de6518cc3a5047609d0bf95d9cb9b734823bf2))
* **deps:** resolve dependabot alerts in JS lockfiles ([#288](https://github.com/Ironsail-llc/genus-os/issues/288)) ([6c0b483](https://github.com/Ironsail-llc/genus-os/commit/6c0b4837fd5f7e00bd5d19a842eecd7d7b0d6d89)), closes [#240](https://github.com/Ironsail-llc/genus-os/issues/240) [#242](https://github.com/Ironsail-llc/genus-os/issues/242) [#244](https://github.com/Ironsail-llc/genus-os/issues/244) [#246](https://github.com/Ironsail-llc/genus-os/issues/246) [#248](https://github.com/Ironsail-llc/genus-os/issues/248) [#231](https://github.com/Ironsail-llc/genus-os/issues/231) [#234](https://github.com/Ironsail-llc/genus-os/issues/234) [#265](https://github.com/Ironsail-llc/genus-os/issues/265) [#201](https://github.com/Ironsail-llc/genus-os/issues/201) [#229](https://github.com/Ironsail-llc/genus-os/issues/229) [#270](https://github.com/Ironsail-llc/genus-os/issues/270) [#237](https://github.com/Ironsail-llc/genus-os/issues/237) [#239](https://github.com/Ironsail-llc/genus-os/issues/239) [#257](https://github.com/Ironsail-llc/genus-os/issues/257) [#198](https://github.com/Ironsail-llc/genus-os/issues/198) [#200](https://github.com/Ironsail-llc/genus-os/issues/200) [#262](https://github.com/Ironsail-llc/genus-os/issues/262) [#192](https://github.com/Ironsail-llc/genus-os/issues/192) [#195](https://github.com/Ironsail-llc/genus-os/issues/195) [#196](https://github.com/Ironsail-llc/genus-os/issues/196) [#197](https://github.com/Ironsail-llc/genus-os/issues/197) [#266](https://github.com/Ironsail-llc/genus-os/issues/266) [#268](https://github.com/Ironsail-llc/genus-os/issues/268) [#269](https://github.com/Ironsail-llc/genus-os/issues/269) [#274](https://github.com/Ironsail-llc/genus-os/issues/274) [#235](https://github.com/Ironsail-llc/genus-os/issues/235) [#236](https://github.com/Ironsail-llc/genus-os/issues/236) [#256](https://github.com/Ironsail-llc/genus-os/issues/256) [#259](https://github.com/Ironsail-llc/genus-os/issues/259) [#260](https://github.com/Ironsail-llc/genus-os/issues/260) [#261](https://github.com/Ironsail-llc/genus-os/issues/261)
* **engine:** benchmark sandbox gates CRM and memory side effects ([#281](https://github.com/Ironsail-llc/genus-os/issues/281)) ([88db582](https://github.com/Ironsail-llc/genus-os/commit/88db582f2baa54d4622cd24d658d9495f9a15c51))
* **engine:** retry transient LLM failures, dedup breaker alerts ([#286](https://github.com/Ironsail-llc/genus-os/issues/286)) ([bcf98e8](https://github.com/Ironsail-llc/genus-os/commit/bcf98e8b193237396cf4628f4f5b80f36ddb2e94))
* **engine:** route alerts by severity and verify delivery ([#282](https://github.com/Ironsail-llc/genus-os/issues/282)) ([e7275f7](https://github.com/Ironsail-llc/genus-os/commit/e7275f74c9a8c3b45a6a9d7ae90ca6535c887c58))
* **engine:** workflow lifecycle cleanup and failure paging ([#283](https://github.com/Ironsail-llc/genus-os/issues/283)) ([14fd987](https://github.com/Ironsail-llc/genus-os/commit/14fd9876632717c5aeb7822710e3e55de451c89a))
* **infra:** harden systemd units and pager against the boot window ([#285](https://github.com/Ironsail-llc/genus-os/issues/285)) ([9e6a006](https://github.com/Ironsail-llc/genus-os/commit/9e6a006c293d4bca52547f56524fadfa4c2310b3))
* **memory:** wall-clock retention, dedup, embedding backfill ([#287](https://github.com/Ironsail-llc/genus-os/issues/287)) ([c2dd5d7](https://github.com/Ironsail-llc/genus-os/commit/c2dd5d71010472e110c47d37ce805e939033c7b0))
* **tests:** isolate skill-creation tests from the live workspace ([#290](https://github.com/Ironsail-llc/genus-os/issues/290)) ([30745f2](https://github.com/Ironsail-llc/genus-os/commit/30745f277f84f137966c8babc463a3f89c1b609d))
* **vision:** disabled-state contract and zero-enrollment guard ([#284](https://github.com/Ironsail-llc/genus-os/issues/284)) ([e6370ca](https://github.com/Ironsail-llc/genus-os/commit/e6370ca9d3cedcd483dd097233ef7d7375298bc0))

## [1.33.3](https://github.com/Ironsail-llc/genus-os/compare/v1.33.2...v1.33.3) (2026-08-20)

### Bug Fixes

* **engine:** agent_runs trigger-type constraint covers every TriggerType value ([#275](https://github.com/Ironsail-llc/genus-os/issues/275)) ([0291148](https://github.com/Ironsail-llc/genus-os/commit/02911483a44fa0a08a1c9b2496423655fea057c7))
* **engine:** planner normalizes LLM plan steps and formatting is non-fatal ([#278](https://github.com/Ironsail-llc/genus-os/issues/278)) ([73b3f7e](https://github.com/Ironsail-llc/genus-os/commit/73b3f7e322c1de5be77aadf56794a7f5ba3aefe8))
* **engine:** register unreachable tool schemas and enforce registry parity ([#277](https://github.com/Ironsail-llc/genus-os/issues/277)) ([a16f440](https://github.com/Ironsail-llc/genus-os/commit/a16f440431364a736ac6ef3466019979916686f5))
* **tests:** tests must never touch the production database ([#276](https://github.com/Ironsail-llc/genus-os/issues/276)) ([b41c2b0](https://github.com/Ironsail-llc/genus-os/commit/b41c2b02c1d7a7cb592270738986a3ab7b00d734))

## [1.33.2](https://github.com/Ironsail-llc/genus-os/compare/v1.33.1...v1.33.2) (2026-08-20)

### Bug Fixes

* **memory:** back off and pace remote generation under rate limits ([#274](https://github.com/Ironsail-llc/genus-os/issues/274)) ([63392dc](https://github.com/Ironsail-llc/genus-os/commit/63392dc31b67533d61bf3aea1309b1ffc4007e6c)), closes [#255](https://github.com/Ironsail-llc/genus-os/issues/255)

## [1.33.1](https://github.com/Ironsail-llc/genus-os/compare/v1.33.0...v1.33.1) (2026-08-20)

### Bug Fixes

* **vision:** runaway-load guardrails for the VLM follow-up path ([#270](https://github.com/Ironsail-llc/genus-os/issues/270)) ([07bf2d2](https://github.com/Ironsail-llc/genus-os/commit/07bf2d299b98564f6f2c532c289674d90caea7d3))
* **vision:** snapshot_path is optional when alerts are suppressed ([#273](https://github.com/Ironsail-llc/genus-os/issues/273)) ([383a6f3](https://github.com/Ironsail-llc/genus-os/commit/383a6f339ac7c01185a9a72fab3125beca64bd8f))

## [1.33.0](https://github.com/Ironsail-llc/genus-os/compare/v1.32.0...v1.33.0) (2026-08-20)

### Features

* **docs:** mkdocs site published via GitHub Pages ([#268](https://github.com/Ironsail-llc/genus-os/issues/268)) ([66719f9](https://github.com/Ironsail-llc/genus-os/commit/66719f911263dc540897c4e9341f78d12708c143))

## [1.32.0](https://github.com/Ironsail-llc/genus-os/compare/v1.31.2...v1.32.0) (2026-08-20)

### Features

* **memory:** flag-gated remote provider for memory generation ([#263](https://github.com/Ironsail-llc/genus-os/issues/263)) ([ef8c4c0](https://github.com/Ironsail-llc/genus-os/commit/ef8c4c058f4132cf051bf31bf4ac434ed11bc61d))

## [1.31.2](https://github.com/Ironsail-llc/genus-os/compare/v1.31.1...v1.31.2) (2026-08-20)

### Bug Fixes

* **security:** untrack instance artifacts leaked into the public repo ([#262](https://github.com/Ironsail-llc/genus-os/issues/262)) ([8a6e399](https://github.com/Ironsail-llc/genus-os/commit/8a6e39920344cc00eeb5678d1b5f26e1a6d43f06)), closes [#260](https://github.com/Ironsail-llc/genus-os/issues/260)

## [1.31.1](https://github.com/Ironsail-llc/genus-os/compare/v1.31.0...v1.31.1) (2026-08-20)

### Bug Fixes

* **engine:** move skill runtime state to state.json sidecars ([#261](https://github.com/Ironsail-llc/genus-os/issues/261)) ([240b345](https://github.com/Ironsail-llc/genus-os/commit/240b3459ca69189c7eaf534a334660500faf59eb))

## [1.31.0](https://github.com/Ironsail-llc/genus-os/compare/v1.30.13...v1.31.0) (2026-08-20)

### Features

* **ops:** install-units.sh renders and verifies repo units ([#259](https://github.com/Ironsail-llc/genus-os/issues/259)) ([03f96e1](https://github.com/Ironsail-llc/genus-os/commit/03f96e16bc9489b3d0d5093c09fe263c41492c99)), closes [#241](https://github.com/Ironsail-llc/genus-os/issues/241)

### Bug Fixes

* **docker:** copy hatch_build.py into the python image build ([#265](https://github.com/Ironsail-llc/genus-os/issues/265)) ([0254597](https://github.com/Ironsail-llc/genus-os/commit/02545973be4991d1cd30a4f09323eab6a0c78f0d)), closes [#258](https://github.com/Ironsail-llc/genus-os/issues/258) [#254](https://github.com/Ironsail-llc/genus-os/issues/254) [#254](https://github.com/Ironsail-llc/genus-os/issues/254)
* **ops:** genericize mirrored drop-ins and render-aware drift checks ([#266](https://github.com/Ironsail-llc/genus-os/issues/266)) ([05aa81e](https://github.com/Ironsail-llc/genus-os/commit/05aa81ed15a2cb88c3e5d6ce7c03e37a706d7cc6)), closes [#252](https://github.com/Ironsail-llc/genus-os/issues/252) [#259](https://github.com/Ironsail-llc/genus-os/issues/259) [#252](https://github.com/Ironsail-llc/genus-os/issues/252)

## [1.30.13](https://github.com/Ironsail-llc/genus-os/compare/v1.30.12...v1.30.13) (2026-08-19)

### Bug Fixes

* **dist:** keep untracked instance SQL out of built wheels ([#258](https://github.com/Ironsail-llc/genus-os/issues/258)) ([02f243f](https://github.com/Ironsail-llc/genus-os/commit/02f243f698d993abe72df5141f2bd57790e0608c)), closes [#244](https://github.com/Ironsail-llc/genus-os/issues/244)

## [1.30.12](https://github.com/Ironsail-llc/genus-os/compare/v1.30.11...v1.30.12) (2026-08-19)

### Bug Fixes

* **memory:** gate autoDream's model unload dance on memory pressure ([#257](https://github.com/Ironsail-llc/genus-os/issues/257)) ([52255f9](https://github.com/Ironsail-llc/genus-os/commit/52255f9b28727f6a2e55c205bc23f6aa3e357e3a))

## [1.30.11](https://github.com/Ironsail-llc/genus-os/compare/v1.30.10...v1.30.11) (2026-08-19)

### Bug Fixes

* **engine:** batch soft runaway-token alerts, make thresholds tunable ([#256](https://github.com/Ironsail-llc/genus-os/issues/256)) ([9d9e928](https://github.com/Ironsail-llc/genus-os/commit/9d9e928a53530b76b71e447714d8b61a4bd16174))

## [1.30.10](https://github.com/Ironsail-llc/genus-os/compare/v1.30.9...v1.30.10) (2026-08-19)

### Bug Fixes

* **llm:** make the Ollama client actually retry with a real budget ([#255](https://github.com/Ironsail-llc/genus-os/issues/255)) ([923d90f](https://github.com/Ironsail-llc/genus-os/commit/923d90f92e0f9590e748ea5132bf1e0ff9945d81))

## [1.30.9](https://github.com/Ironsail-llc/genus-os/compare/v1.30.8...v1.30.9) (2026-08-19)

### Bug Fixes

* **ops:** guardrail-watch orders after postgres and survives DB loss ([#253](https://github.com/Ironsail-llc/genus-os/issues/253)) ([ca6d374](https://github.com/Ironsail-llc/genus-os/commit/ca6d374f15ad86ddaccf4098831a5c2f768938df))

## [1.30.8](https://github.com/Ironsail-llc/genus-os/compare/v1.30.7...v1.30.8) (2026-08-19)

### Bug Fixes

* **ops:** drop backup mount from engine sandbox, mirror live hardening ([#252](https://github.com/Ironsail-llc/genus-os/issues/252)) ([27abe4c](https://github.com/Ironsail-llc/genus-os/commit/27abe4c40626a1d78c65a7b1f172a03a6a2998d5))

## [1.30.7](https://github.com/Ironsail-llc/genus-os/compare/v1.30.6...v1.30.7) (2026-08-19)

### Bug Fixes

* **engine:** /restart writes the restart-request file, not sudo ([#251](https://github.com/Ironsail-llc/genus-os/issues/251)) ([0604099](https://github.com/Ironsail-llc/genus-os/commit/0604099d08c5733978f1afd929a40987288b7ff4))

## [1.30.6](https://github.com/Ironsail-llc/genus-os/compare/v1.30.5...v1.30.6) (2026-08-19)

### Bug Fixes

* **dist:** bundle the agent catalog and a generic starter agent ([#249](https://github.com/Ironsail-llc/genus-os/issues/249)) ([a6e93ca](https://github.com/Ironsail-llc/genus-os/commit/a6e93caf19265dd23142a45fec1be84e79d8bc54))

## [1.30.5](https://github.com/Ironsail-llc/genus-os/compare/v1.30.4...v1.30.5) (2026-08-19)

### Bug Fixes

* **dist:** installer resolves paths outside site-packages installs ([#248](https://github.com/Ironsail-llc/genus-os/issues/248)) ([7ae1933](https://github.com/Ironsail-llc/genus-os/commit/7ae19335548af3a2516cf9d907bc41535865e31e)), closes [#245](https://github.com/Ironsail-llc/genus-os/issues/245)

## [1.30.4](https://github.com/Ironsail-llc/genus-os/compare/v1.30.3...v1.30.4) (2026-08-19)

### Bug Fixes

* **config:** load the workspace .env that init writes ([#247](https://github.com/Ironsail-llc/genus-os/issues/247)) ([40693c2](https://github.com/Ironsail-llc/genus-os/commit/40693c2f817652f634639d47289830f6a939f89c))

## [1.30.3](https://github.com/Ironsail-llc/genus-os/compare/v1.30.2...v1.30.3) (2026-08-19)

### Bug Fixes

* **docker:** copy the scaffold templates into the python image build ([#254](https://github.com/Ironsail-llc/genus-os/issues/254)) ([376e2ad](https://github.com/Ironsail-llc/genus-os/commit/376e2adf870c7d193cc397da65874c97546ef684)), closes [#250](https://github.com/Ironsail-llc/genus-os/issues/250)

## [1.30.2](https://github.com/Ironsail-llc/genus-os/compare/v1.30.1...v1.30.2) (2026-08-18)

### Bug Fixes

* **cli:** init next-steps match the install mode ([#246](https://github.com/Ironsail-llc/genus-os/issues/246)) ([0113234](https://github.com/Ironsail-llc/genus-os/commit/0113234ec3da709ce1a1471288b4d10df8794591))
* **docker:** include the scaffold templates in the build context ([#250](https://github.com/Ironsail-llc/genus-os/issues/250)) ([0b47423](https://github.com/Ironsail-llc/genus-os/commit/0b47423340c2a44ee2420394479eaad481c22d30)), closes [#245](https://github.com/Ironsail-llc/genus-os/issues/245) [245/#246](https://github.com/245/genus-os/issues/246)

## [1.30.1](https://github.com/Ironsail-llc/genus-os/compare/v1.30.0...v1.30.1) (2026-08-18)

### Bug Fixes

* **dist:** ship the init scaffold in the wheel via package data ([#245](https://github.com/Ironsail-llc/genus-os/issues/245)) ([0e32135](https://github.com/Ironsail-llc/genus-os/commit/0e321357b40430f701f9c238c73c7f487bd08378))

## [1.30.0](https://github.com/Ironsail-llc/genus-os/compare/v1.29.2...v1.30.0) (2026-08-18)

### Features

* **dashboard:** premium redesign with aurora tokens, light/dark themes, cmd-k ([#220](https://github.com/Ironsail-llc/genus-os/issues/220)) ([976fc99](https://github.com/Ironsail-llc/genus-os/commit/976fc999b50e11a0ed52a4e3f138289ebb46bd27))

## [1.29.2](https://github.com/Ironsail-llc/genus-os/compare/v1.29.1...v1.29.2) (2026-08-18)

### Bug Fixes

* **dist:** working demo compose and honest PyPI card metadata ([#243](https://github.com/Ironsail-llc/genus-os/issues/243)) ([814a3d5](https://github.com/Ironsail-llc/genus-os/commit/814a3d556a249d88f9cd508c7cc4bfa8de67b741))

### Documentation

* fix dead clone URLs and the serve scope claim ([#242](https://github.com/Ironsail-llc/genus-os/issues/242)) ([45a051d](https://github.com/Ironsail-llc/genus-os/commit/45a051dff51b4299a77846a7b32af54ef54e1630))

## [1.29.1](https://github.com/Ironsail-llc/genus-os/compare/v1.29.0...v1.29.1) (2026-08-17)

### Bug Fixes

* **ops:** prune WAL despite rclone failures, dedup pages, install scripts ([#241](https://github.com/Ironsail-llc/genus-os/issues/241)) ([c8c074c](https://github.com/Ironsail-llc/genus-os/commit/c8c074c9668008ba1bef2f1d5609462aa4da304f))

## [1.29.0](https://github.com/Ironsail-llc/genus-os/compare/v1.28.2...v1.29.0) (2026-08-17)

### Features

* **engine:** catch up missed cron runs on scheduler start ([#240](https://github.com/Ironsail-llc/genus-os/issues/240)) ([9e9ae7e](https://github.com/Ironsail-llc/genus-os/commit/9e9ae7ef53930c5906b9885c26e64c9ec531c512))

## [1.28.2](https://github.com/Ironsail-llc/genus-os/compare/v1.28.1...v1.28.2) (2026-08-17)

### Bug Fixes

* **memory:** run the decay pass in budgeted chunks off the event loop ([#239](https://github.com/Ironsail-llc/genus-os/issues/239)) ([c3c411e](https://github.com/Ironsail-llc/genus-os/commit/c3c411ec355193136bf8ea675e037aa3219b3b85))

## [1.28.1](https://github.com/Ironsail-llc/genus-os/compare/v1.28.0...v1.28.1) (2026-08-17)

### Bug Fixes

* **engine:** deliver alerts and defuse the stall-watchdog leak ([#238](https://github.com/Ironsail-llc/genus-os/issues/238)) ([8700a2f](https://github.com/Ironsail-llc/genus-os/commit/8700a2fe0b5c61aafba58eb5eeef5b3f3f89351e))

## [1.28.0](https://github.com/Ironsail-llc/genus-os/compare/v1.27.3...v1.28.0) (2026-08-17)

### Features

* **memory:** ship the tenancy, correctness and eval train ([#235](https://github.com/Ironsail-llc/genus-os/issues/235)) ([72dc65d](https://github.com/Ironsail-llc/genus-os/commit/72dc65d81b4899a80c064123c662d6fec9051eb4))

## [1.27.3](https://github.com/Ironsail-llc/genus-os/compare/v1.27.2...v1.27.3) (2026-08-17)

### Bug Fixes

* **docker:** drop the bundled npm CLI from the app runtime image ([#236](https://github.com/Ironsail-llc/genus-os/issues/236)) ([42872d9](https://github.com/Ironsail-llc/genus-os/commit/42872d9acc8e045c26198892f366d35362d8fc4c))

### Documentation

* **README:** position the platform around plugin extensibility ([#234](https://github.com/Ironsail-llc/genus-os/issues/234)) ([907f92b](https://github.com/Ironsail-llc/genus-os/commit/907f92ba92fd5f69a53f1d59db01723dd3dca5fb))

## [1.27.2](https://github.com/Ironsail-llc/genus-os/compare/v1.27.1...v1.27.2) (2026-08-17)

### Bug Fixes

* **ci:** pin ruff, fix litellm drift, allowlist npm bundled-dep audit ([#232](https://github.com/Ironsail-llc/genus-os/issues/232)) ([0a778cb](https://github.com/Ironsail-llc/genus-os/commit/0a778cb532fd1bf870723d4d6080df8321aefba8))

## [1.27.1](https://github.com/Ironsail-llc/genus-os/compare/v1.27.0...v1.27.1) (2026-07-17)

### Bug Fixes

* **migrate:** tolerate instance-local legacy migrations in reconcile ([#222](https://github.com/Ironsail-llc/genus-os/issues/222)) ([5900a71](https://github.com/Ironsail-llc/genus-os/commit/5900a71e78f4e5418dac7934266e60b91d56c688))

## [1.27.0](https://github.com/Ironsail-llc/genus-os/compare/v1.26.0...v1.27.0) (2026-07-17)

### Features

* **identity:** unified identity context and per-user access control ([#221](https://github.com/Ironsail-llc/genus-os/issues/221)) ([bcec304](https://github.com/Ironsail-llc/genus-os/commit/bcec30473a989417cb765e2b0213f0a9530c42bc))

## [1.26.0](https://github.com/Ironsail-llc/genus-os/compare/v1.25.0...v1.26.0) (2026-07-16)

### Features

* **auth:** seamless dashboard sign-in via Cloudflare Access header trust ([#219](https://github.com/Ironsail-llc/genus-os/issues/219)) ([9aaa8ce](https://github.com/Ironsail-llc/genus-os/commit/9aaa8ce7f0bb29473f6c773f55a9d67fb6c1399d))

## [1.25.0](https://github.com/Ironsail-llc/genus-os/compare/v1.24.0...v1.25.0) (2026-07-15)

### Features

* **canvas:** live declarative binding — the model renders your system ([#218](https://github.com/Ironsail-llc/genus-os/issues/218)) ([1f7596d](https://github.com/Ironsail-llc/genus-os/commit/1f7596d24f579c47034604a4eb656d31f5d6a881))

## [1.24.0](https://github.com/Ironsail-llc/genus-os/compare/v1.23.0...v1.24.0) (2026-07-15)

### Features

* **helm:** canvas bridge — the LLM's live, propose-only rendering surface ([#217](https://github.com/Ironsail-llc/genus-os/issues/217)) ([1e70530](https://github.com/Ironsail-llc/genus-os/commit/1e70530f7d59bfb23515ceb79511744d4b1509ee))

## [1.23.0](https://github.com/Ironsail-llc/genus-os/compare/v1.22.0...v1.23.0) (2026-07-15)

### Features

* **controls:** add DB-backed guardrail control plane and Controls tab ([#215](https://github.com/Ironsail-llc/genus-os/issues/215)) ([557bc5a](https://github.com/Ironsail-llc/genus-os/commit/557bc5a5e9a11c15d75635dc765b9c2594ebf9d2))
* **helm:** operator accounting tabs — fleet, runs, workflows, health ([#216](https://github.com/Ironsail-llc/genus-os/issues/216)) ([ffe85bf](https://github.com/Ironsail-llc/genus-os/commit/ffe85bfe295ec4ca2db44fefe37f2b05afac6ee4))

## [1.22.0](https://github.com/Ironsail-llc/genus-os/compare/v1.21.0...v1.22.0) (2026-07-14)

### Features

* **platform:** harden Genus OS production foundation ([#176](https://github.com/Ironsail-llc/genus-os/issues/176)) ([47a9691](https://github.com/Ironsail-llc/genus-os/commit/47a9691c86ecaa92089f3371335a19521d7558c6))

## [1.21.0](https://github.com/Ironsail-llc/genus-os/compare/v1.20.5...v1.21.0) (2026-07-14)

### Features

* **dr:** archive WAL and take base backups — RPO 24h to ~15min, drilled ([#214](https://github.com/Ironsail-llc/genus-os/issues/214)) ([afc71b8](https://github.com/Ironsail-llc/genus-os/commit/afc71b88a44cc10d63bb8922343a37e98b4ac324))

## [1.20.5](https://github.com/Ironsail-llc/genus-os/compare/v1.20.4...v1.20.5) (2026-07-14)

### Bug Fixes

* **app:** the test suite could not sanitize — jsdom, and a real XSS guard ([#213](https://github.com/Ironsail-llc/genus-os/issues/213)) ([18b48df](https://github.com/Ironsail-llc/genus-os/commit/18b48df500a2ab669b0cc44145b5aa64d1a1787f)), closes [#162](https://github.com/Ironsail-llc/genus-os/issues/162)

## [1.20.4](https://github.com/Ironsail-llc/genus-os/compare/v1.20.3...v1.20.4) (2026-07-14)

### Bug Fixes

* **rls:** close the last superuser bypass, and make an inert RLS loud ([#212](https://github.com/Ironsail-llc/genus-os/issues/212)) ([755f79b](https://github.com/Ironsail-llc/genus-os/commit/755f79bf8e0cc87f599537e6b8727d611eed5dd0))

## [1.20.3](https://github.com/Ironsail-llc/genus-os/compare/v1.20.2...v1.20.3) (2026-07-14)

### Bug Fixes

* **backup:** the primary backup must page when it fails ([#211](https://github.com/Ironsail-llc/genus-os/issues/211)) ([dcdafec](https://github.com/Ironsail-llc/genus-os/commit/dcdafec8c6f43719f95666d60d280701e06d3b53))

## [1.20.2](https://github.com/Ironsail-llc/genus-os/compare/v1.20.1...v1.20.2) (2026-07-14)

### Bug Fixes

* **boot:** survive a cold boot, and let the pager page during one ([#210](https://github.com/Ironsail-llc/genus-os/issues/210)) ([9b80236](https://github.com/Ironsail-llc/genus-os/commit/9b8023670c809c28d1b954cda79a065c1e0986a4))

## [1.20.1](https://github.com/Ironsail-llc/genus-os/compare/v1.20.0...v1.20.1) (2026-07-14)

### Bug Fixes

* **sandbox:** unblock containers, and record what the gate actually found ([#209](https://github.com/Ironsail-llc/genus-os/issues/209)) ([104f9d6](https://github.com/Ironsail-llc/genus-os/commit/104f9d68b447d3d3c50f763a93592de8d4637d08)), closes [#207](https://github.com/Ironsail-llc/genus-os/issues/207) [#205](https://github.com/Ironsail-llc/genus-os/issues/205)

## [1.20.0](https://github.com/Ironsail-llc/genus-os/compare/v1.19.1...v1.20.0) (2026-07-14)

### Features

* **engine:** make the sandbox actually sandbox exec ([#207](https://github.com/Ironsail-llc/genus-os/issues/207)) ([2d7cd70](https://github.com/Ironsail-llc/genus-os/commit/2d7cd7086de0310aa17e03151cda3deb1da37287)), closes [#205](https://github.com/Ironsail-llc/genus-os/issues/205) [#201](https://github.com/Ironsail-llc/genus-os/issues/201) [#205](https://github.com/Ironsail-llc/genus-os/issues/205)

## [1.19.1](https://github.com/Ironsail-llc/genus-os/compare/v1.19.0...v1.19.1) (2026-07-14)

### Bug Fixes

* **bridge:** bind the tenant on the bridge's raw connection ([#208](https://github.com/Ironsail-llc/genus-os/issues/208)) ([34e6e80](https://github.com/Ironsail-llc/genus-os/commit/34e6e80b1196d4c3ff10a01731423bbd83fd4c1f))

## [1.19.0](https://github.com/Ironsail-llc/genus-os/compare/v1.18.1...v1.19.0) (2026-07-14)

### Features

* **engine:** fully-anchored exec allowlist patterns ([#206](https://github.com/Ironsail-llc/genus-os/issues/206)) ([17423b3](https://github.com/Ironsail-llc/genus-os/commit/17423b3052c9cc4818bb8e0eced76eb192ca4d08)), closes [#205](https://github.com/Ironsail-llc/genus-os/issues/205)

## [1.18.1](https://github.com/Ironsail-llc/genus-os/compare/v1.18.0...v1.18.1) (2026-07-14)

### Bug Fixes

* **security:** block the sudo path to root, and correct the sandbox flag ([#205](https://github.com/Ironsail-llc/genus-os/issues/205)) ([501398f](https://github.com/Ironsail-llc/genus-os/commit/501398fb40126b00494a386102375f6cc3e6ed0f))

## [1.18.0](https://github.com/Ironsail-llc/genus-os/compare/v1.17.0...v1.18.0) (2026-07-14)

### Features

* **security:** row-level security backstop for tenant isolation ([#203](https://github.com/Ironsail-llc/genus-os/issues/203)) ([f4afe09](https://github.com/Ironsail-llc/genus-os/commit/f4afe093a1715a604be6e3ad359ed4b5ef8bebad))

### Bug Fixes

* **ops:** verify only the generations we actually retain offsite ([#204](https://github.com/Ironsail-llc/genus-os/issues/204)) ([1211564](https://github.com/Ironsail-llc/genus-os/commit/1211564a3aac241bde4137a52fe092452ecddb7b))

## [1.17.0](https://github.com/Ironsail-llc/genus-os/compare/v1.16.2...v1.17.0) (2026-07-14)

### Features

* **engine:** circuit breaker on the LLM fallback chain ([#202](https://github.com/Ironsail-llc/genus-os/issues/202)) ([18ab730](https://github.com/Ironsail-llc/genus-os/commit/18ab730c9fd5d74d1dde08b8e7610b0f0801a1ef))

## [1.16.2](https://github.com/Ironsail-llc/genus-os/compare/v1.16.1...v1.16.2) (2026-07-14)

### Bug Fixes

* **security:** sandbox fails closed under enforce ([#201](https://github.com/Ironsail-llc/genus-os/issues/201)) ([803cd30](https://github.com/Ironsail-llc/genus-os/commit/803cd30c2578aa38105a171adf16a626856ffbfb))

## [1.16.1](https://github.com/Ironsail-llc/genus-os/compare/v1.16.0...v1.16.1) (2026-07-14)

### Bug Fixes

* **engine:** never silently drop a guardrail audit write ([#200](https://github.com/Ironsail-llc/genus-os/issues/200)) ([ed34be1](https://github.com/Ironsail-llc/genus-os/commit/ed34be14180701a0a5cee4a98e415ed1cd6a3b23)), closes [#184](https://github.com/Ironsail-llc/genus-os/issues/184) [#187](https://github.com/Ironsail-llc/genus-os/issues/187)

## [1.16.0](https://github.com/Ironsail-llc/genus-os/compare/v1.15.6...v1.16.0) (2026-07-14)

### Features

* **ops:** nag on session goals that have stopped moving ([#199](https://github.com/Ironsail-llc/genus-os/issues/199)) ([caaa735](https://github.com/Ironsail-llc/genus-os/commit/caaa7355ff06efd0d6b183f982dda548f67b0795))

## [1.15.6](https://github.com/Ironsail-llc/genus-os/compare/v1.15.5...v1.15.6) (2026-07-14)

### Bug Fixes

* **ops:** upload only the retained backup generations ([#198](https://github.com/Ironsail-llc/genus-os/issues/198)) ([f81ce3a](https://github.com/Ironsail-llc/genus-os/commit/f81ce3a33f692bdaf11783a9a21bd3a47db71305)), closes [#192](https://github.com/Ironsail-llc/genus-os/issues/192)

## [1.15.5](https://github.com/Ironsail-llc/genus-os/compare/v1.15.4...v1.15.5) (2026-07-13)

### Bug Fixes

* **security:** enforce the human-approval gate, now that it is real ([#197](https://github.com/Ironsail-llc/genus-os/issues/197)) ([16b84ab](https://github.com/Ironsail-llc/genus-os/commit/16b84ab5d9357bb570f9473cb30b2b7da4e81ea7)), closes [#186](https://github.com/Ironsail-llc/genus-os/issues/186)

## [1.15.4](https://github.com/Ironsail-llc/genus-os/compare/v1.15.3...v1.15.4) (2026-07-13)

### Bug Fixes

* **security:** worker runs must keep the agent's guardrails ([#196](https://github.com/Ironsail-llc/genus-os/issues/196)) ([a590f48](https://github.com/Ironsail-llc/genus-os/commit/a590f48b20009792ed6f1283d49cadda8e2a01bd))

## [1.15.3](https://github.com/Ironsail-llc/genus-os/compare/v1.15.2...v1.15.3) (2026-07-13)

### Bug Fixes

* **engine:** make guardrail alerts reach the operator, from every consumer ([#195](https://github.com/Ironsail-llc/genus-os/issues/195)) ([3f24045](https://github.com/Ironsail-llc/genus-os/commit/3f240459e2d5ca0ce84b68682242282d29b97795)), closes [#190](https://github.com/Ironsail-llc/genus-os/issues/190) [#194](https://github.com/Ironsail-llc/genus-os/issues/194) [#194](https://github.com/Ironsail-llc/genus-os/issues/194) [#179](https://github.com/Ironsail-llc/genus-os/issues/179) [#180](https://github.com/Ironsail-llc/genus-os/issues/180)

## [1.15.2](https://github.com/Ironsail-llc/genus-os/compare/v1.15.1...v1.15.2) (2026-07-13)

### Bug Fixes

* **engine:** deliver operator alerts the database will actually accept ([#194](https://github.com/Ironsail-llc/genus-os/issues/194)) ([0d4227e](https://github.com/Ironsail-llc/genus-os/commit/0d4227ecf5540ad0f691692891b208effc2b64be)), closes [#190](https://github.com/Ironsail-llc/genus-os/issues/190)

## [1.15.1](https://github.com/Ironsail-llc/genus-os/compare/v1.15.0...v1.15.1) (2026-07-13)

### Bug Fixes

* **security:** enforce memory-fact drift detection (rip 7) ([#193](https://github.com/Ironsail-llc/genus-os/issues/193)) ([49181e1](https://github.com/Ironsail-llc/genus-os/commit/49181e18184fd0877e205e88f21fd3f9e2860518)), closes [#3](https://github.com/Ironsail-llc/genus-os/issues/3) [#184](https://github.com/Ironsail-llc/genus-os/issues/184) [#187](https://github.com/Ironsail-llc/genus-os/issues/187) [#186](https://github.com/Ironsail-llc/genus-os/issues/186) [#190](https://github.com/Ironsail-llc/genus-os/issues/190)

## [1.15.0](https://github.com/Ironsail-llc/genus-os/compare/v1.14.5...v1.15.0) (2026-07-13)

### Features

* **ops:** replicate backups offsite with verification and paging ([#192](https://github.com/Ironsail-llc/genus-os/issues/192)) ([1717e00](https://github.com/Ironsail-llc/genus-os/commit/1717e00d34cc9dd29318077b54773be304749615)), closes [#179](https://github.com/Ironsail-llc/genus-os/issues/179)

## [1.14.5](https://github.com/Ironsail-llc/genus-os/compare/v1.14.4...v1.14.5) (2026-07-13)

### Bug Fixes

* **security:** make cli runs obey the daemon's guardrails ([#191](https://github.com/Ironsail-llc/genus-os/issues/191)) ([a689438](https://github.com/Ironsail-llc/genus-os/commit/a689438a467158110b6b049de5e75969e482d076))

## [1.14.4](https://github.com/Ironsail-llc/genus-os/compare/v1.14.3...v1.14.4) (2026-07-13)

### Bug Fixes

* **security:** enforce exec allowlist shell-metacharacter block ([#189](https://github.com/Ironsail-llc/genus-os/issues/189)) ([124dc1f](https://github.com/Ironsail-llc/genus-os/commit/124dc1f1baf8f850f93d5208d8e69422ed8251a4)), closes [#2](https://github.com/Ironsail-llc/genus-os/issues/2) [#187](https://github.com/Ironsail-llc/genus-os/issues/187) [#187](https://github.com/Ironsail-llc/genus-os/issues/187)

## [1.14.3](https://github.com/Ironsail-llc/genus-os/compare/v1.14.2...v1.14.3) (2026-07-13)

### Bug Fixes

* **engine:** make the alert rung of the enforcement ladder real ([#190](https://github.com/Ironsail-llc/genus-os/issues/190)) ([ce2b74c](https://github.com/Ironsail-llc/genus-os/commit/ce2b74c8ff5b10fe196eb534452f4c52b77f43d7)), closes [#184](https://github.com/Ironsail-llc/genus-os/issues/184) [#187](https://github.com/Ironsail-llc/genus-os/issues/187) [#186](https://github.com/Ironsail-llc/genus-os/issues/186)

## [1.14.2](https://github.com/Ironsail-llc/genus-os/compare/v1.14.1...v1.14.2) (2026-07-13)

### Bug Fixes

* **engine:** accept sandbox host in the config validator ([#188](https://github.com/Ironsail-llc/genus-os/issues/188)) ([af88742](https://github.com/Ironsail-llc/genus-os/commit/af887428d6435f07c33631632dcc530ffac17dfd)), closes [#185](https://github.com/Ironsail-llc/genus-os/issues/185)

## [1.14.1](https://github.com/Ironsail-llc/genus-os/compare/v1.14.0...v1.14.1) (2026-07-13)

### Bug Fixes

* **engine:** persist observe-mode guardrail findings as evidence ([#187](https://github.com/Ironsail-llc/genus-os/issues/187)) ([d414a9a](https://github.com/Ironsail-llc/genus-os/commit/d414a9a3ed40ed1570c60aa73fd275b58332bf3d)), closes [#2](https://github.com/Ironsail-llc/genus-os/issues/2)

## [1.14.0](https://github.com/Ironsail-llc/genus-os/compare/v1.13.2...v1.14.0) (2026-07-13)

### Features

* **agents:** document sandbox host opt-out in the manifest schema ([#185](https://github.com/Ironsail-llc/genus-os/issues/185)) ([13e251c](https://github.com/Ironsail-llc/genus-os/commit/13e251c81a59fd76f13960598447de57d00c3844))

### Bug Fixes

* **docs:** record that the human-approval gate is inert, not soaked clean ([#186](https://github.com/Ironsail-llc/genus-os/issues/186)) ([ca44448](https://github.com/Ironsail-llc/genus-os/commit/ca444481f3ffb367f1a0480457fa2c93d18f1425)), closes [#3](https://github.com/Ironsail-llc/genus-os/issues/3)

## [1.13.2](https://github.com/Ironsail-llc/genus-os/compare/v1.13.1...v1.13.2) (2026-07-13)

### Bug Fixes

* **engine:** record audit trail when injection scan blocks a run ([#184](https://github.com/Ironsail-llc/genus-os/issues/184)) ([e3d16bc](https://github.com/Ironsail-llc/genus-os/commit/e3d16bc13d6fd3ac60b603c6aa3c02c7e5d98dd7)), closes [#182](https://github.com/Ironsail-llc/genus-os/issues/182)

## [1.13.1](https://github.com/Ironsail-llc/genus-os/compare/v1.13.0...v1.13.1) (2026-07-13)

### Bug Fixes

* **security:** enforce prompt-injection scan guardrail ([#182](https://github.com/Ironsail-llc/genus-os/issues/182)) ([7802d01](https://github.com/Ironsail-llc/genus-os/commit/7802d017afa79030e3d9e4753c32156b554396be)), closes [#1](https://github.com/Ironsail-llc/genus-os/issues/1)

## [1.13.0](https://github.com/Ironsail-llc/genus-os/compare/v1.12.0...v1.13.0) (2026-07-13)

### Features

* **infra:** page operator via Telegram when critical units fail ([#179](https://github.com/Ironsail-llc/genus-os/issues/179)) ([3072b8a](https://github.com/Ironsail-llc/genus-os/commit/3072b8a00ab3e903e6a174c8b56012ffee826048))

## [1.12.0](https://github.com/Ironsail-llc/genus-os/compare/v1.11.1...v1.12.0) (2026-07-13)

### Features

* **connectors:** MCP 2026-07-28 dual-mode client + version-tolerant bridge ([#174](https://github.com/Ironsail-llc/genus-os/issues/174)) ([70e0d3f](https://github.com/Ironsail-llc/genus-os/commit/70e0d3f709c71f659b2db06dff17d80628e04ce4))
* **engine:** flag manifest with soak-deadline nags in guardrail watch ([#180](https://github.com/Ironsail-llc/genus-os/issues/180)) ([2183357](https://github.com/Ironsail-llc/genus-os/commit/218335776b79cb296221e2bf33724dead5243b60)), closes [#178](https://github.com/Ironsail-llc/genus-os/issues/178)

## [1.11.1](https://github.com/Ironsail-llc/genus-os/compare/v1.11.0...v1.11.1) (2026-07-13)

### Bug Fixes

* **engine:** restore OpenRouter + resolve dated response slugs ([#177](https://github.com/Ironsail-llc/genus-os/issues/177)) ([b0ac85b](https://github.com/Ironsail-llc/genus-os/commit/b0ac85beda74be97cc9886fc335a032692a168f5))

## [1.11.0](https://github.com/Ironsail-llc/genus-os/compare/v1.10.1...v1.11.0) (2026-07-13)

### Features

* **engine:** completion contracts + accretion gate live caller ([#172](https://github.com/Ironsail-llc/genus-os/issues/172)) ([e93b267](https://github.com/Ironsail-llc/genus-os/commit/e93b267b90ad6016ec172f4300fe8466d9a91bfd))

## [1.10.1](https://github.com/Ironsail-llc/genus-os/compare/v1.10.0...v1.10.1) (2026-07-13)

### Bug Fixes

* **engine:** approval-manager e2e coverage + dropped-keyboard bug ([#171](https://github.com/Ironsail-llc/genus-os/issues/171)) ([07e534d](https://github.com/Ironsail-llc/genus-os/commit/07e534d7032956a76bd2eba652d5a3e118f7f0d2))

## [1.10.0](https://github.com/Ironsail-llc/genus-os/compare/v1.9.0...v1.10.0) (2026-07-03)

### Features

* **engine:** cache-hit-rate metrics + catalog-driven prompt caching ([#173](https://github.com/Ironsail-llc/genus-os/issues/173)) ([8a9833f](https://github.com/Ironsail-llc/genus-os/commit/8a9833f24fe2a379e9fe97896d2c14130bda5d5e))
* **engine:** live-run visibility + Telegram steer/interrupt ([#170](https://github.com/Ironsail-llc/genus-os/issues/170)) ([58b1d93](https://github.com/Ironsail-llc/genus-os/commit/58b1d9384657b39da42ae77b4e97fb6277e97b0b))

## [1.9.0](https://github.com/Ironsail-llc/genus-os/compare/v1.8.0...v1.9.0) (2026-07-02)

### Features

* **auth:** multi-user SSO login + bridge JWT sessions (Phase A, shadow mode) ([#145](https://github.com/Ironsail-llc/genus-os/issues/145)) ([8603a68](https://github.com/Ironsail-llc/genus-os/commit/8603a68fef32eff1b7a34b33687dfb9e4b254972))

### Bug Fixes

* **engine:** reconcile autoDream robustness — deep-mode, symlink-safe fallback, single-owner ([#150](https://github.com/Ironsail-llc/genus-os/issues/150)) ([8ed2c04](https://github.com/Ironsail-llc/genus-os/commit/8ed2c043ec90db2e6371ac1cdcb8ebff6281478a))
* **engine:** wire federation responder + code-enforce curator dry-run ([#169](https://github.com/Ironsail-llc/genus-os/issues/169)) ([9c7b274](https://github.com/Ironsail-llc/genus-os/commit/9c7b2747622c530e5f9b1169ff0c84dc36ef9efa))
* **helm:** reference ghcr-credentials pull secret for private images ([#141](https://github.com/Ironsail-llc/genus-os/issues/141)) ([c7e3ade](https://github.com/Ironsail-llc/genus-os/commit/c7e3adeac04cf2afadada8092c4a8f2a7a7ecde6))

### Documentation

* **helm:** add staging URL hint + release-and-build CI gating ([#135](https://github.com/Ironsail-llc/genus-os/issues/135)) ([54a00b4](https://github.com/Ironsail-llc/genus-os/commit/54a00b400ae99c561a8a2de2e0cd10c76a28c4d4))

### Code Refactoring

* **crm:** break the engine↔CRM import cycle behind a hooks seam ([#144](https://github.com/Ironsail-llc/genus-os/issues/144)) ([41c7b71](https://github.com/Ironsail-llc/genus-os/commit/41c7b7189fdb4fd1582bc1a698a83611cf339851))

## [1.8.0](https://github.com/Ironsail-llc/genus-os/compare/v1.7.0...v1.8.0) (2026-07-02)

### Features

* **memory:** recall/anti-churn/cognitive-layer upgrade + engine phase-a ([#166](https://github.com/Ironsail-llc/genus-os/issues/166)) ([27586c6](https://github.com/Ironsail-llc/genus-os/commit/27586c6e3b579b06f6921d7b673088f275e9f5e6))

## [1.7.0](https://github.com/Ironsail-llc/genus-os/compare/v1.6.0...v1.7.0) (2026-07-02)

### Features

* **engine:** wave 2 — federation transport, goal-judge, HA leader, accretion ([#156](https://github.com/Ironsail-llc/genus-os/issues/156)) ([1017974](https://github.com/Ironsail-llc/genus-os/commit/1017974afa22b2835350c6751a75e62f7853ac30))

## [1.6.0](https://github.com/Ironsail-llc/genus-os/compare/v1.5.0...v1.6.0) (2026-07-02)

### Features

* **engine:** wave 2 — HA dedup, OTLP observability & SIEM audit ([#155](https://github.com/Ironsail-llc/genus-os/issues/155)) ([98de1ab](https://github.com/Ironsail-llc/genus-os/commit/98de1ab53f267a665cf943d0a87151b0139071c0))

## [1.5.0](https://github.com/Ironsail-llc/genus-os/compare/v1.4.0...v1.5.0) (2026-07-02)

### Features

* **engine:** wave 2 — code search, safe-eval, model catalog, tokenizer, memory ([#154](https://github.com/Ironsail-llc/genus-os/issues/154)) ([75615ca](https://github.com/Ironsail-llc/genus-os/commit/75615ca5af8e312cc3e7ca494a24cc3d40de8632))

## [1.4.0](https://github.com/Ironsail-llc/genus-os/compare/v1.3.0...v1.4.0) (2026-07-02)

### Features

* **engine:** wave 1 — activate built-but-dark subsystems ([#153](https://github.com/Ironsail-llc/genus-os/issues/153)) ([5eaa868](https://github.com/Ironsail-llc/genus-os/commit/5eaa86890287f802218cd5af6940069fa391621f))

## [1.3.0](https://github.com/Ironsail-llc/genus-os/compare/v1.2.0...v1.3.0) (2026-07-02)

### Features

* **engine:** wave 1 — fleet RBAC, sandboxing, approval & injection guards ([#152](https://github.com/Ironsail-llc/genus-os/issues/152)) ([251f0ce](https://github.com/Ironsail-llc/genus-os/commit/251f0ce690d11388c652644ff3689983a60d8989))

## [1.2.0](https://github.com/Ironsail-llc/genus-os/compare/v1.1.1...v1.2.0) (2026-07-02)

### Features

* **engine:** wave 1 — audit substrate, honesty & low-risk security ([#151](https://github.com/Ironsail-llc/genus-os/issues/151)) ([58dd51e](https://github.com/Ironsail-llc/genus-os/commit/58dd51ef525d71999fa94c97c73a48cab1c1b844))

## [1.1.1](https://github.com/Ironsail-llc/genus-os/compare/v1.1.0...v1.1.1) (2026-06-04)

### Bug Fixes

* **tasks:** consolidate + harden task-answer feature, integration suite & deps ([#149](https://github.com/Ironsail-llc/genus-os/issues/149)) ([7c59312](https://github.com/Ironsail-llc/genus-os/commit/7c5931271da25208691dd9d2d0db600f7e0e3b74)), closes [#128](https://github.com/Ironsail-llc/genus-os/issues/128) [#139](https://github.com/Ironsail-llc/genus-os/issues/139) [#140](https://github.com/Ironsail-llc/genus-os/issues/140) [#121](https://github.com/Ironsail-llc/genus-os/issues/121) [#147](https://github.com/Ironsail-llc/genus-os/issues/147) [#128](https://github.com/Ironsail-llc/genus-os/issues/128)

### Tests

* **crm:** integration suite + checkpoint TodoList persistence ([#140](https://github.com/Ironsail-llc/genus-os/issues/140)) ([1c4669d](https://github.com/Ironsail-llc/genus-os/commit/1c4669d2812bc686b23b3cb0317088ae206b60bd))

## [1.1.0](https://github.com/Ironsail-llc/genus-os/compare/v1.0.0...v1.1.0) (2026-05-29)

### Features

* **engine:** promote unfinished todo_write items to CRM subtasks ([#128](https://github.com/Ironsail-llc/genus-os/issues/128)) ([bc536b8](https://github.com/Ironsail-llc/genus-os/commit/bc536b886eeb01d2f3a3d75c05f5535e69c067d6)), closes [#126](https://github.com/Ironsail-llc/genus-os/issues/126)

## 1.0.0 (2026-05-28)

### Features

* absorb ~/clawd/ into brain/ — single-repo migration ([0da3795](https://github.com/Ironsail-llc/genus-os/commit/0da3795ecbe51dd46112b96fe2d99f9cdc80423a))
* activate PostgreSQL vault, destroy Vaultwarden ([80f5c24](https://github.com/Ironsail-llc/genus-os/commit/80f5c2464fb71dcc63cfe37ca7b0039bb32a5a1e))
* add --trust flag to federation connect for skipping signature verification ([4af8f7a](https://github.com/Ironsail-llc/genus-os/commit/4af8f7ad78e1db96edfd743b4e06ce14361d3cd7))
* add agent data passthrough to dashboard pipeline ([aac7c6f](https://github.com/Ironsail-llc/genus-os/commit/aac7c6f3558615e2a1318f830e941a42a96014ed))
* add agent task coordination system ([a1f2073](https://github.com/Ironsail-llc/genus-os/commit/a1f20738d51c5b5cc00ef49b6fcefaff7f18469a))
* add business layer app (Next.js 16 + Dockview live dashboard) ([1ce15ce](https://github.com/Ironsail-llc/genus-os/commit/1ce15ce8b9986cef3e0e8c9783fb2de81943de0c))
* add CI governance — CodeQL, PR labeler, stale bot, pre-commit.ci ([#3](https://github.com/Ironsail-llc/genus-os/issues/3)) ([251ec60](https://github.com/Ironsail-llc/genus-os/commit/251ec602fed2d41ff85762217ad0d035c1a4fdfc))
* add computer use — desktop control + browser automation for agents ([40ead41](https://github.com/Ironsail-llc/genus-os/commit/40ead4176135ae799776ae03fb660d2ea6f4c1f5))
* add computer use — desktop control + browser automation for agents ([a013ff8](https://github.com/Ironsail-llc/genus-os/commit/a013ff82e2277215d22500afdbf912ce8b47b861))
* add duplicate prevention guards and reduce email crons to hourly ([9beaad1](https://github.com/Ironsail-llc/genus-os/commit/9beaad19c27453d1c3684ad62dee228b45908a72))
* add dynamic owner identity and setup wizard ([4e24345](https://github.com/Ironsail-llc/genus-os/commit/4e24345e0a3cbb27bd916e1cdf392a39d356d4fc))
* add Google Workspace CLI (gws) integration — 8 native engine tools ([6702e24](https://github.com/Ironsail-llc/genus-os/commit/6702e2426d211b060104e73dd3cffee5a9419848))
* add gws_gmail_reply tool to fix email threading + close leaked coroutines in RLM tests ([46336d3](https://github.com/Ironsail-llc/genus-os/commit/46336d32aab711872afc6e609fa0ebea101641af))
* add Kokoro TTS, Impetus One bridge proxy, dashboard hardening, and bridge watchdog ([7250b4e](https://github.com/Ironsail-llc/genus-os/commit/7250b4ea9c2b64378b0722606df0956b71a29fa1))
* add make_call tool — outbound phone calls for agents ([5ac960e](https://github.com/Ironsail-llc/genus-os/commit/5ac960ec899fb00447cdecac971e4596aa8e8c6d))
* add Ollama keep_alive settings and memory pressure checks ([ecf3ea8](https://github.com/Ironsail-llc/genus-os/commit/ecf3ea87938f2102fec46e2bb83f0d79ea9c6d2e))
* add Princess Freya (PF) edge node support and fix model failover ([6a0e4b9](https://github.com/Ironsail-llc/genus-os/commit/6a0e4b9ed7f811683169aa994c1cb1fed916ebdf))
* add SETUP benchmark logging to runner execute path ([34ecc90](https://github.com/Ironsail-llc/genus-os/commit/34ecc90575b1088293acee31eaff2edf95c1ef5f))
* add SETUP benchmark logging to runner execute path ([87a0e11](https://github.com/Ironsail-llc/genus-os/commit/87a0e1169495ad9ae9a755559e91f2ad259f1dce))
* add TUI — Textual terminal dashboard for engine monitoring ([ddd21af](https://github.com/Ironsail-llc/genus-os/commit/ddd21afdb8de1ce289592f729c929f884f63ddbe))
* Agent Architect — autonomous fleet evolution pipeline ([#64](https://github.com/Ironsail-llc/genus-os/issues/64)) ([0ceb4be](https://github.com/Ironsail-llc/genus-os/commit/0ceb4bec3efe0cb5160507b36283fcade6b90be2))
* agent builder enhancement — full-chain validation, wizard, eval framework, hub metadata ([72cd5d5](https://github.com/Ironsail-llc/genus-os/commit/72cd5d5a174e2a82c76f4d219443f18ca4454e39))
* Agent Engine v2 — 10 enhancements for reliability, intelligence, and safety ([3c98bfe](https://github.com/Ironsail-llc/genus-os/commit/3c98bfeb5c2fe3c74a6293223d91584f8facaffc))
* agent template system — parameterized bundles with variable resolution, CLI, and installer ([576c78b](https://github.com/Ironsail-llc/genus-os/commit/576c78b73140ac983fba40b516670cfb0a683c27))
* agent-as-code system with YAML manifests, validation, and git-tracked runtime ([e31f55e](https://github.com/Ironsail-llc/genus-os/commit/e31f55e36cc53fd8a625ad6b624d1e0488d56236))
* agentic autonomy — error recovery, helper spawning, replanning, progress tracking ([9963db3](https://github.com/Ironsail-llc/genus-os/commit/9963db3587e06bcdd2e46f5efa882b97a18bfca8))
* apply local patches to gateway and remove comms symlink ([650083c](https://github.com/Ironsail-llc/genus-os/commit/650083c16f1defb891aae77613926f0f9189ec68))
* audit completeness + tiered data retention ([47cc8d2](https://github.com/Ironsail-llc/genus-os/commit/47cc8d24f49954779aa1d84a6a3e9e1d64ff7020))
* audit enrichment — user_id as first-class audit column ([a4677b9](https://github.com/Ironsail-llc/genus-os/commit/a4677b9549b58419708951338d6b774abec515a8))
* AutoAgent — meta-agent harness optimization via benchmarks ([#59](https://github.com/Ironsail-llc/genus-os/issues/59)) ([fad6baf](https://github.com/Ironsail-llc/genus-os/commit/fad6baf27c9f3d699315beebacaf66d660687001))
* autonomous skill creation — agents create and improve skills ([5d0d0e8](https://github.com/Ironsail-llc/genus-os/commit/5d0d0e8861daabd6453e021e307f8261dbb9921e))
* autoresearch — iterative business metric optimization agent ([e761ea3](https://github.com/Ironsail-llc/genus-os/commit/e761ea346a92bfc5453f63df68c55465f0b9009b))
* browser automation upgrade — DOM distillation, ref resolution, vision fallback ([fa7a3d0](https://github.com/Ironsail-llc/genus-os/commit/fa7a3d0e3b0676265041d66d53b5234d9b4b3cba))
* Claude Code parity — skills, CLI, IDE WebSocket, MCP client ([c4c8313](https://github.com/Ironsail-llc/genus-os/commit/c4c831300a7037d92554e4bc555c078dfaad0e68))
* Claude Managed Agents integration package ([ac05ccb](https://github.com/Ironsail-llc/genus-os/commit/ac05ccb056c2b0a9e836e9fd71ac23d38b5f239e))
* CLAUDE.md overhaul + consolidate brain JS servers into Python engine ([53da2c1](https://github.com/Ironsail-llc/genus-os/commit/53da2c1cca8d6414a756442babc0b6382dd5dac5))
* complete pre-fork hardening — 6 phases, 814+ tests, FORK READY ([4c70e92](https://github.com/Ironsail-llc/genus-os/commit/4c70e9295b74b18cffed0e840efd75a09893a0e6))
* comprehensive CI pipeline — 7 parallel jobs, security scanning ([4566e0e](https://github.com/Ironsail-llc/genus-os/commit/4566e0eacaf63ef8aa84a948cf8f05f5df185b15))
* consolidated Nightwatch — single nightly autonomous improvement agent ([c01e16e](https://github.com/Ironsail-llc/genus-os/commit/c01e16e2e32031bc4738868aa1b6fd4056e644c2))
* context optimization + model registry + RLM deep research ([98be813](https://github.com/Ironsail-llc/genus-os/commit/98be813bd5b75ca57a94bd14e89c3dcdcd2659ab))
* Conway + KAIROS + Buddy — always-on agent platform upgrade ([#57](https://github.com/Ironsail-llc/genus-os/issues/57)) ([d1330d9](https://github.com/Ironsail-llc/genus-os/commit/d1330d9c2abc294019d82dcdb07d2eb37b0ed493))
* CRM as source of truth, circuit breaker recovery, guardrail fix, dedup generalization ([1adc7d4](https://github.com/Ironsail-llc/genus-os/commit/1adc7d469371af841fb1e7fb8399c9dab89c1b62))
* deep mode always plans first + deep reasoning engine endpoints ([0e54eda](https://github.com/Ironsail-llc/genus-os/commit/0e54edaa3436478347689013a9c1a867b2d9da06))
* **deploy:** wire staging rollout + label-driven deploy + prod bump ([#131](https://github.com/Ironsail-llc/genus-os/issues/131)) ([fb5ce63](https://github.com/Ironsail-llc/genus-os/commit/fb5ce635b825fa0ada2ac519a205b4ea55cbf503))
* devops report pipeline + multi-tenant telegram + benchmark summary cron ([a4455f6](https://github.com/Ironsail-llc/genus-os/commit/a4455f60a4a24e9fcb9b2c75bcd454ded0e2e1fd))
* eager tool result compression + context offloading ([aaa29bd](https://github.com/Ironsail-llc/genus-os/commit/aaa29bd05492cc8addf66c9ef07a3df83f126723))
* end-to-end agent pipeline — workflow engine, tool fixes, validation ([987e8db](https://github.com/Ironsail-llc/genus-os/commit/987e8dbee0f4d21674172fe4b9f8265fdb8065b8))
* engine enhancements — session export, plan mode improvements ([7006fb1](https://github.com/Ironsail-llc/genus-os/commit/7006fb18efb087adaa1d50acd81b0e47a4695014))
* engine freeze detection — sd_notify watchdog + external health monitor ([89f33e3](https://github.com/Ironsail-llc/genus-os/commit/89f33e3337018fb73c755fa61c4919827054758c))
* engine hardening — session warmth, robustness, context management, observability ([260beb2](https://github.com/Ironsail-llc/genus-os/commit/260beb2ec390fc272b03ce53dd36a409294dabc8))
* engine parity with Claude Code — cache tokens, fleet defaults, prompt caching, proactive compaction, structured streaming ([5f9a4ac](https://github.com/Ironsail-llc/genus-os/commit/5f9a4ac86daac622a33bed194622c490d3227658))
* engine tools — JIRA, GitHub, identity, metrics, report renderer ([#82](https://github.com/Ironsail-llc/genus-os/issues/82)) ([d1b6a07](https://github.com/Ironsail-llc/genus-os/commit/d1b6a0758fe62689a6bbd4df9e66c5da8f4e7cc1))
* **engine:** add Codex subscription provider ([#125](https://github.com/Ironsail-llc/genus-os/issues/125)) ([7259ddd](https://github.com/Ironsail-llc/genus-os/commit/7259ddd5c5bf73a4f7c4f9f1a56c5fc0624aa482))
* **engine:** benchmark grading + delivery/escalation/observability ([636e975](https://github.com/Ironsail-llc/genus-os/commit/636e975d34e49576cc3248bbc5d2f1e9c23deed5))
* **engine:** GWS fixes, devops report pipeline, benchmark sandbox + connector bridge ([#120](https://github.com/Ironsail-llc/genus-os/issues/120)) ([50c5efe](https://github.com/Ironsail-llc/genus-os/commit/50c5efe90b8661c97306996aeae6ae2ef600f55b))
* **engine:** thread planner on by default + observability ([#126](https://github.com/Ironsail-llc/genus-os/issues/126)) ([bd85ed0](https://github.com/Ironsail-llc/genus-os/commit/bd85ed025e8f7a22ea16fb517056aec59a55d622)), closes [#124](https://github.com/Ironsail-llc/genus-os/issues/124) [#124](https://github.com/Ironsail-llc/genus-os/issues/124)
* **engine:** Tier 1 upgrade — Hermes pattern rips (Phase 0 + 9 rips) ([#137](https://github.com/Ironsail-llc/genus-os/issues/137)) ([b915307](https://github.com/Ironsail-llc/genus-os/commit/b915307f25cd6608d8485212114fbee632ce0921)), closes [#136](https://github.com/Ironsail-llc/genus-os/issues/136) [#120](https://github.com/Ironsail-llc/genus-os/issues/120)
* enterprise engine upgrade — 6 features for sustained autonomous coding ([#53](https://github.com/Ironsail-llc/genus-os/issues/53)) ([b1d43d6](https://github.com/Ironsail-llc/genus-os/commit/b1d43d6ec01e3c4bb9f2f5ab47e317e2ba125020))
* enterprise hardening — 8-phase reliability, observability, and quality overhaul ([#60](https://github.com/Ironsail-llc/genus-os/issues/60)) ([8e0b91f](https://github.com/Ironsail-llc/genus-os/commit/8e0b91f79b118c6b2b5480f92ce3d0ebc199193f))
* event-driven hooks, agent manifests, and validation improvements ([35ac695](https://github.com/Ironsail-llc/genus-os/commit/35ac6958c8fce1e43fd3dc2b5f2d053ed420dd44))
* fast Telegram alerts for important emails via supervisor relay ([5c48c50](https://github.com/Ironsail-llc/genus-os/commit/5c48c50076cc47eca14dd30a93a921bd02d50033))
* federation package — peer-to-peer instance networking ([e357653](https://github.com/Ironsail-llc/genus-os/commit/e3576531638df59a88e87fcf4511baeaa9bc2565))
* gap closure — parallel scale, hooks, teams, sandbox, marketplace, compliance ([b3be16d](https://github.com/Ironsail-llc/genus-os/commit/b3be16ddb540c12f164e8e9e121586354236c1f7))
* Genus OS platform separation — remove instance data, genericize identity ([1ab49c8](https://github.com/Ironsail-llc/genus-os/commit/1ab49c8101ccac697d2bbb79aa4c17d48d03d29e))
* goal-driven self-improvement + experiment lock resilience ([#96](https://github.com/Ironsail-llc/genus-os/issues/96)) ([41ec5b4](https://github.com/Ironsail-llc/genus-os/commit/41ec5b468a0e97af7599b8794b30bd2d9ab00967)), closes [#97](https://github.com/Ironsail-llc/genus-os/issues/97)
* goal-oriented self-improvement + agent reviews ([#93](https://github.com/Ironsail-llc/genus-os/issues/93)) ([7d80b5c](https://github.com/Ironsail-llc/genus-os/commit/7d80b5cf08c71c1bde03b95d81cc699659d793b1))
* graduated fact-preserving context compaction ([f9fcfe4](https://github.com/Ironsail-llc/genus-os/commit/f9fcfe47c219604751c341e208e2e9bf68a82294))
* heartbeat → hourly status report with time context ([#10](https://github.com/Ironsail-llc/genus-os/issues/10)) ([fc081f9](https://github.com/Ironsail-llc/genus-os/commit/fc081f9879003c3e87ace22b707e66d4eec135d3))
* heartbeat overhaul + requires_human flag — task-centric reports, no silent auto-close ([664e494](https://github.com/Ironsail-llc/genus-os/commit/664e494cf4b37e31b6f8bc966a2021c75e0e47bd))
* Helm UI refresh + CI pipeline + README rewrite ([9fd8fac](https://github.com/Ironsail-llc/genus-os/commit/9fd8facaa9a73e6d0801e8cda95ed7dad6eb7bce))
* **helm:** add genus-os Helm chart with unit tests, lint and schema CI ([#130](https://github.com/Ironsail-llc/genus-os/issues/130)) ([954611d](https://github.com/Ironsail-llc/genus-os/commit/954611db4ace369a53027a0c5a748c39ebc2d8d0))
* **helm:** dynamic owner identity via ROBOTHOR_OWNER_NAME env var ([6b07ab4](https://github.com/Ironsail-llc/genus-os/commit/6b07ab415f7b976f6192e67454effbf893e6840d))
* **helm:** improve canvas rendering, error reporting, and throttle ([f4f7cff](https://github.com/Ironsail-llc/genus-os/commit/f4f7cff1b5a15fd0396a12fdb189f7eb1a9e631d))
* **helm:** LLM-friendly DataTable props and error reporting in renderer ([65ef740](https://github.com/Ironsail-llc/genus-os/commit/65ef740a5a7c62d8835983565390286c8d0d472a))
* hierarchical tenant access — parent reads child data ([b3ce746](https://github.com/Ironsail-llc/genus-os/commit/b3ce746b23504cf1595db24d41d97362f2479f0a))
* import OpenClaw as gateway subsystem ([f084bbe](https://github.com/Ironsail-llc/genus-os/commit/f084bbee08b9fd3ad6c010ea3542c52968ecc317))
* in-conversation todo list system (Claude Code parity) ([#56](https://github.com/Ironsail-llc/genus-os/issues/56)) ([4d9a3d5](https://github.com/Ironsail-llc/genus-os/commit/4d9a3d55ab0e713ed797467799d648cc52ee7f22))
* internalized intelligence — KG growth, curiosity engine, self-model, event bus ([#92](https://github.com/Ironsail-llc/genus-os/issues/92)) ([8171622](https://github.com/Ironsail-llc/genus-os/commit/8171622f8c8dbcdca41e8c13a4ccfa052780a39c))
* learning loop — structured user model + run outcome assessment ([d1bad2b](https://github.com/Ironsail-llc/genus-os/commit/d1bad2bb655adab8be14dded04a99118332068c8))
* leverage OpenClaw 2026.2.25 — cron health, maxConcurrent, schedule fixes ([806ff95](https://github.com/Ironsail-llc/genus-os/commit/806ff957b3ce26180b3ea51485b1c7b241bc624b))
* make infrastructure first-class — vault, profiles, scaffold, tunnel ([91124ce](https://github.com/Ironsail-llc/genus-os/commit/91124cec3e73d4cfbb6e778d2f473b01ac90e434))
* Memory consolidation — kill dual code paths, single canonical package ([be9bdfd](https://github.com/Ironsail-llc/genus-os/commit/be9bdfd7252a9ac502f15d7cd119859eebcbcae6))
* memory system v4.2 — intra-day consolidation, cross-domain insights, fix broken pipeline ([55f023d](https://github.com/Ironsail-llc/genus-os/commit/55f023da0fe2b0b56887249aac4d1d3bd30c8980))
* Memory v4 — hybrid search, quality gates, interactive warmup, DAL consolidation ([fc33bcc](https://github.com/Ironsail-llc/genus-os/commit/fc33bccb9b1229d5a14747a606d84d8b428bcc78))
* merge complete robothor package into main repo — single repo, 441 tests ([5bfd3a6](https://github.com/Ironsail-llc/genus-os/commit/5bfd3a6804a757b90d3b826851fb7191bde894f8))
* merge supervisor into main agent + lint fixes ([ef57545](https://github.com/Ironsail-llc/genus-os/commit/ef57545b7dda1d65302db3eb0fdb51b71146590a))
* multi-platform delivery — registry pattern + Slack integration ([96d5f2a](https://github.com/Ironsail-llc/genus-os/commit/96d5f2af8126ac8b8b8fbf1200ecccf80899945a))
* multi-tenancy platform, memory hardening, and Helm app-shell ([9c4b992](https://github.com/Ironsail-llc/genus-os/commit/9c4b9929dc66eb8432adf191c63b8a8d7144929c))
* NemoClaw-inspired onboarding, template library, and UX improvements ([19eee68](https://github.com/Ironsail-llc/genus-os/commit/19eee686b15d9ecad036c9a810bb065173d911e8))
* nested sub-agent system — spawn_agent and spawn_agents tools ([8899a65](https://github.com/Ironsail-llc/genus-os/commit/8899a656d0e621b407a807204c5ad02f7982676e))
* Nightwatch Claude Code worktrees — self-healing + self-improving via isolated git worktrees ([732dda6](https://github.com/Ironsail-llc/genus-os/commit/732dda6e969dc2a51b77a662637f8b3058be95b5))
* Nightwatch self-improving agent system — git tools, analytics, overnight PRs ([b461417](https://github.com/Ironsail-llc/genus-os/commit/b461417b614f10b4ccbf612f72e18d9168dbb3d4))
* observability quick wins — delivery_status, tool event tracking, enriched health check ([1fdfc41](https://github.com/Ironsail-llc/genus-os/commit/1fdfc41acf893c4bccc71dc25ca2815f2b6b6b7f))
* operator identity — one source of truth for who owns this instance ([#97](https://github.com/Ironsail-llc/genus-os/issues/97)) ([e757033](https://github.com/Ironsail-llc/genus-os/commit/e757033bba9bad9d6a9960099f1a7ae88b28b508))
* overhaul heartbeat from passive monitor to active CEO ([2059e16](https://github.com/Ironsail-llc/genus-os/commit/2059e167663d517ee598f534d6dc03c7fbcc41c0))
* per-agent RPG scoring — Buddy + Helm + AutoAgent merge ([#63](https://github.com/Ironsail-llc/genus-os/issues/63)) ([b6a53d4](https://github.com/Ironsail-llc/genus-os/commit/b6a53d43c4093f1dca1ee4c4fd9a04992e82e1bb))
* persistent chat history for Telegram & webchat ([f35a0fe](https://github.com/Ironsail-llc/genus-os/commit/f35a0fe5e88bf96730a698a1b0e9670da76d80e2))
* photo-based face enrollment + presence-aware alert suppression ([8cae6bb](https://github.com/Ironsail-llc/genus-os/commit/8cae6bbbee97fbb0007ba0f159a7850671e65eb4))
* plan mode — explore before executing with approval workflow ([#8](https://github.com/Ironsail-llc/genus-os/issues/8)) ([32fa246](https://github.com/Ironsail-llc/genus-os/commit/32fa2461c2e2b6bbef4b1dcbea705d71931b158f))
* platform cohesion — CLAUDE.md layering, leak prevention, upgrade command ([#80](https://github.com/Ironsail-llc/genus-os/issues/80)) ([e85a4aa](https://github.com/Ironsail-llc/genus-os/commit/e85a4aa335e2e7a798bb86a403c44b8335bbc735))
* platform import/export + client onboarding ([883552f](https://github.com/Ironsail-llc/genus-os/commit/883552fb19b127c9cac503cb188b75121cead138))
* prompt injection defenses — exec allowlist, write path restrict, content tagging ([6464434](https://github.com/Ironsail-llc/genus-os/commit/64644340fd2fdab6e7435be64e6e73fa6cdc53b2))
* prune stale agent_schedules on startup + status update ([409d6bc](https://github.com/Ironsail-llc/genus-os/commit/409d6bc11cd1db867c89aded857d540695ea3785))
* replace hardcoded Impetus One with generic business adapter system ([f09a488](https://github.com/Ironsail-llc/genus-os/commit/f09a488a2a4dc510c2f9fd6398926d0d6b42f8fd))
* role-based permission enforcement — single gate in dispatch ([ec64b35](https://github.com/Ironsail-llc/genus-os/commit/ec64b354371c66fa675f03f2e4500e586ae58b7b))
* session goal — DAL-backed long-running operator objectives ([6ccb732](https://github.com/Ironsail-llc/genus-os/commit/6ccb7327023d6e7e802d23bd9b3729dc0a89167b))
* smart meeting scheduling pipeline — auto-schedule or booking link ([22d4483](https://github.com/Ironsail-llc/genus-os/commit/22d4483803298762f9e800b7014471fcfa91442a))
* smart meeting scheduling with booking link tracking + mandatory Google Meet ([1bd30a5](https://github.com/Ironsail-llc/genus-os/commit/1bd30a5a4a6f883bebecbfae6dfc832d3f730265))
* SOTA memory system — episodes, procedures, preferences, chat, outcomes, breadcrumbs ([#98](https://github.com/Ironsail-llc/genus-os/issues/98)) ([3c1e108](https://github.com/Ironsail-llc/genus-os/commit/3c1e1082343056943abda9b2182457f86a1835d8)), closes [#97](https://github.com/Ironsail-llc/genus-os/issues/97) [#97](https://github.com/Ironsail-llc/genus-os/issues/97)
* stage-1 thread pool — ranked view of open multi-beat work ([e5090b8](https://github.com/Ironsail-llc/genus-os/commit/e5090b849350e145d397b7001111cb14b4da5ed6))
* stage-2 verification — acceptance blocks + pending-marker filter ([9423c3b](https://github.com/Ironsail-llc/genus-os/commit/9423c3b5d956ffd356d25bcc05110d43f63e1a93))
* stage-3 stall classifier + auto-sweep + collaboration pings ([daf84e0](https://github.com/Ironsail-llc/genus-os/commit/daf84e08a132ea81814954ce8ec5b823ccc31ac3))
* static analysis phase 2 — near-strict mypy + 6 new ruff rules ([7e77e63](https://github.com/Ironsail-llc/genus-os/commit/7e77e63b19baa88b8ca7178d8e1f68f56866049c))
* streaming UX — kill dead air during tool execution and multi-step runs ([7ce910e](https://github.com/Ironsail-llc/genus-os/commit/7ce910e6a76850ef8cee71b2158d8fd6e25bd5a6))
* switch local generation to Nemotron 3 Super, fix model registry tests ([e8fb1b1](https://github.com/Ironsail-llc/genus-os/commit/e8fb1b14d97aa0586c72c8c50ee9e5a5f5590b89))
* switch local generation to Nemotron 3 Super, fix model registry tests ([77b41ac](https://github.com/Ironsail-llc/genus-os/commit/77b41ac893f1d6ea92f543cdf33ff2d980b84cda))
* thread user identity through execution pipeline ([313efbb](https://github.com/Ironsail-llc/genus-os/commit/313efbbcaba33a57370d201fd399690e8ace6214))
* timeout diagnosis & detection overhaul ([2077e65](https://github.com/Ironsail-llc/genus-os/commit/2077e650ae659b91aca9191c4eb8639cb05e8bff))
* triage inbox pipeline, hub client API, CI improvements, guardrail allowlists ([07e6d20](https://github.com/Ironsail-llc/genus-os/commit/07e6d20f3eefd5db592ecf10ca4bc52cb4ad0081))
* unified agent goals — merge session_goal + manifest goals + thread pool ([d20a06e](https://github.com/Ironsail-llc/genus-os/commit/d20a06ee19531327d37bc2bee17a927463a0746f))
* unified session — Telegram + Helm share one conversation ([#7](https://github.com/Ironsail-llc/genus-os/issues/7)) ([34a37f0](https://github.com/Ironsail-llc/genus-os/commit/34a37f0ac03c8a0bb9faa2fb0cfc845b7ec59f75))
* unify Robothor — gateway manager, CLI, config gen, migration ([3f38fe1](https://github.com/Ironsail-llc/genus-os/commit/3f38fe1e5bda05467a26c8e995c242c696493b75))
* user identity resolution — bot knows who it's talking to ([5c94a25](https://github.com/Ironsail-llc/genus-os/commit/5c94a25a90f037b4518c879fa7f7e2d0d00f8111))
* VLM photo analysis, DB url helper, multi-tenant user lookup, guardrail + live-goal gate ([7aa5f23](https://github.com/Ironsail-llc/genus-os/commit/7aa5f234236d745b4de61daafaa53184a0e25507))
* wire Helm chat to Agent Engine — replace OpenClaw WebSocket with HTTP/SSE ([c3ccda7](https://github.com/Ironsail-llc/genus-os/commit/c3ccda7e79885817e54d813a25a3ed24fbed6c98))

### Bug Fixes

* add "sleeping" health tier for agents outside their active cron window ([7471e73](https://github.com/Ironsail-llc/genus-os/commit/7471e73aa13b0f447e706853d78096486a975e78))
* add per-chunk timeout to streaming loop — stalled streams now fall back ([3172df7](https://github.com/Ironsail-llc/genus-os/commit/3172df713de1a107b8d90ff9212d927f8ca4c643))
* add Telegram conversation history, empty choices guard, dead tool cleanup ([0ec26ff](https://github.com/Ironsail-llc/genus-os/commit/0ec26ff884e6d7cc65bc07dfc7f5de39dd7d8185))
* add type annotations to test message lists for mypy ([716d393](https://github.com/Ironsail-llc/genus-os/commit/716d3934099bf53aaae13c05c85b248e18ea7674))
* audit and fix package README, pyproject.toml, CLI stubs, and RBAC tests ([0fc3e5c](https://github.com/Ironsail-llc/genus-os/commit/0fc3e5c376115a78f5647c8c98d1f16cf775a3f0))
* auto-add Philip as attendee on all calendar events ([c9d68ee](https://github.com/Ironsail-llc/genus-os/commit/c9d68eea94ecf4f23c7d001fd9b7d9b8fca5d493))
* canary agent timeout 120→300s — planning overhead needs headroom ([099eb15](https://github.com/Ironsail-llc/genus-os/commit/099eb1584480f7e7b34d5be1b0552fe28e3a963c))
* case-insensitive email matching in Gmail reply/send duplicate guards ([a983a2f](https://github.com/Ironsail-llc/genus-os/commit/a983a2fc2f145eb3efdf6e567667f8c43bb19035))
* CI — mypy no-any-return in tui, stub fetch in visual-panel test ([0275933](https://github.com/Ironsail-llc/genus-os/commit/0275933726d1f1b2031a2a9f2a14d0e7bf3e8774))
* CI green — mypy errors, test discovery, missing RBAC manifest ([e69bec6](https://github.com/Ironsail-llc/genus-os/commit/e69bec662f5d7e648a4e0dc65882127abae8fe2c))
* CI green — skip manifest-dependent tests in clean checkout ([cc7ee5b](https://github.com/Ironsail-llc/genus-os/commit/cc7ee5bd501c7919e0eae4f4dece292e62a3123c))
* CI pipeline — gitleaks CLI, pnpm 10, narrow bridge tests ([0a69d94](https://github.com/Ironsail-llc/genus-os/commit/0a69d94bd910f62274db74d281b3f8537aa8d956))
* **ci:** CI-only failures + mypy 2.0 buddy_auditor ([eb0dd43](https://github.com/Ironsail-llc/genus-os/commit/eb0dd436f42831e5fccf127aa224b0f1bafe73c3))
* **ci:** restore green pipeline after 2026-04-21 consolidation drift ([2ee2f2b](https://github.com/Ironsail-llc/genus-os/commit/2ee2f2bfac4d33ad19c7172228ba879763588d3d))
* **claude:** remove out-of-bounds symlink blocking ArgoCD sync ([#132](https://github.com/Ironsail-llc/genus-os/issues/132)) ([e926132](https://github.com/Ironsail-llc/genus-os/commit/e926132a7732a26f84c3d3b68dd996ab9c1410d9)), closes [#131](https://github.com/Ironsail-llc/genus-os/issues/131)
* clean up remaining clawd paths after brain migration ([9f60353](https://github.com/Ironsail-llc/genus-os/commit/9f603535260f958a80c2d493e332ee47218eb2e6))
* close cross-tenant memory data leak ([37b85fe](https://github.com/Ironsail-llc/genus-os/commit/37b85fefc647f3d07ce1ffd53e67afd05ab61d59))
* complete Nightwatch pipeline — review tasks, safety timeouts, LLM timeouts ([47f5d49](https://github.com/Ironsail-llc/genus-os/commit/47f5d4971eaa491007acef2e3ec87a6b6768c0ba))
* correct sla_deadline → sla_deadline_at column name in list_tasks_summary ([f192b71](https://github.com/Ironsail-llc/genus-os/commit/f192b7143cad57ca00a7e48e7bbe52a2a8f1cd10))
* CRM bridge failures, calendar false positives, Helm SSE robustness ([857e588](https://github.com/Ironsail-llc/genus-os/commit/857e5882b1f1edb625eb8dd6b6e903c9d3ab82ca))
* **crm:** task system data contract — history kind enum, autonomy val… ([#124](https://github.com/Ironsail-llc/genus-os/issues/124)) ([02f4fe2](https://github.com/Ironsail-llc/genus-os/commit/02f4fe259adacffa1d9e9c7a34e146f3fb787b7b))
* deep_reason RLM tool — correct constructor API, route models via OpenRouter ([a0d2b1e](https://github.com/Ironsail-llc/genus-os/commit/a0d2b1ec463f2325d463c170ce8eb2d9296ab302))
* deterministic email pipeline — event-driven workflow + metadata backfill ([70ad3f6](https://github.com/Ironsail-llc/genus-os/commit/70ad3f6400d4e6a63b14a152eec016e0644720db))
* disable Nightwatch agents + fix broken cost tracking ([39bd13c](https://github.com/Ironsail-llc/genus-os/commit/39bd13cf681f1ca850bc31679b5358a2d2a9eced))
* eliminate mass zombie events — timeout scope + async DB init + reaper completeness ([fd860a7](https://github.com/Ironsail-llc/genus-os/commit/fd860a7d67b05f502129686adae8d6feb325274b))
* eliminate Telegram rate-limit delays — stop stream-editing, deliver final ([13973b7](https://github.com/Ironsail-llc/genus-os/commit/13973b76f2baff096763a20db6539f25cfe153e0))
* email pipeline — concurrency dedup, notification constraint, truncation safety ([ebfecd7](https://github.com/Ironsail-llc/genus-os/commit/ebfecd76d9cb347d279230b08b012186163ac9fe))
* email pipeline — correct gog commands, write urgency/category, expand validation ([b514a33](https://github.com/Ironsail-llc/genus-os/commit/b514a33e094fc3be242ca57cf30bc74a9a27aa09))
* extract email constant, hoist regex, log guard errors, deprecate send threading params ([345fe16](https://github.com/Ironsail-llc/genus-os/commit/345fe16b16d28b098cb627a05cb46ca99b66d9e2))
* heartbeat resurfacing stale/resolved issues — engine-level task dedup + escalation query ([8612b72](https://github.com/Ironsail-llc/genus-os/commit/8612b72b6acf79bc9e0dde9bd8adbe533783b0a7))
* heartbeat Telegram delivery — env var fallback chain + unexpanded-var guard ([9bfef03](https://github.com/Ironsail-llc/genus-os/commit/9bfef031cf373c63adcf0fb16c1acf986c1967a6))
* Helm chat reliability + mobile responsive layout ([9a93dc5](https://github.com/Ironsail-llc/genus-os/commit/9a93dc599f5354d66004056c4f4bd1587f2f7deb))
* Helm dashboard — welcome JSON parse crash, chart quote validation, system prompt guard ([6a21dec](https://github.com/Ironsail-llc/genus-os/commit/6a21decb1245d956a0b8c63f7e566387a7f98f8e))
* Helm dashboard error handling ([#44](https://github.com/Ironsail-llc/genus-os/issues/44)) ([7975697](https://github.com/Ironsail-llc/genus-os/commit/797569760ccc347766e03d090ad4e0a9699e1ca5))
* Helm mobile UX overhaul — chat-first, fixed tab bar, responsive grids ([7e8f8fe](https://github.com/Ironsail-llc/genus-os/commit/7e8f8fe975d1f3e423cf1c42c402f2faeab4f295))
* improve GitHub stats — merged_by tracking, week-over-week, draft exclusion ([f7cd900](https://github.com/Ironsail-llc/genus-os/commit/f7cd900bfe7f86bf0d0f90d96c9057da4144ef00))
* increase agent timeoutSeconds to prevent model fallback chain exhaustion ([291efca](https://github.com/Ironsail-llc/genus-os/commit/291efcabdaa9620058dacc4bb65ccfb9db7443fa))
* increase pytest timeout to 30s for CI runner compatibility ([5a6558d](https://github.com/Ironsail-llc/genus-os/commit/5a6558de435f8470c36762064ae9b8636a152d7b))
* increase test_total_limit margin for security preamble + time context overhead ([d308ddd](https://github.com/Ironsail-llc/genus-os/commit/d308dddc4ab20cb3bbf1b376d8a9f76864ca0339))
* lint + format — import sorting, ruff format on 5 files ([6eefbb3](https://github.com/Ironsail-llc/genus-os/commit/6eefbb3705cfd19dd853c13a6532711f608637cd))
* loosen model preference test for nemotron-3-super generation model ([9601310](https://github.com/Ironsail-llc/genus-os/commit/96013101449a24791fed3e7dfffacb6f9f4f99eb))
* main agent fallback order — Kimi K2.5 before Gemini Pro ([8a5c6cb](https://github.com/Ironsail-llc/genus-os/commit/8a5c6cb6e41deca03aa6c318a9bd788ae21c9950))
* mark vision tests to prevent CI runner OOM ([6ca09cf](https://github.com/Ironsail-llc/genus-os/commit/6ca09cfb40fe69c6cf292d910a57f70a12cc8bca))
* mock Redis lock in autodream tests to prevent stale-lock failures ([2539320](https://github.com/Ironsail-llc/genus-os/commit/253932098c3440a726a900786910bd93bc49f41e))
* model fallback reliability + correct agent model assignments ([26d5fe8](https://github.com/Ironsail-llc/genus-os/commit/26d5fe8cfd9c01851c6ba39033088a75466f9866))
* morning briefing + evening wind-down agents — instruction_file, model, tools, warmup ([ae19b0c](https://github.com/Ironsail-llc/genus-os/commit/ae19b0c0eff9ddbe54bb9acdf55e0eac085382ae))
* mypy no-any-return errors in lifecycle.py ([23e2e19](https://github.com/Ironsail-llc/genus-os/commit/23e2e19b36dc3146f100ce4afefb301aeed8d1c3))
* ON CONFLICT safety for batch inserts, remove dead streaming code, add tests ([be4a526](https://github.com/Ironsail-llc/genus-os/commit/be4a5265660b075cfa03b8602614579813705084))
* overnight stability — tenant-aware blocks, missing columns, watchdog tuning ([#84](https://github.com/Ironsail-llc/genus-os/issues/84)) ([68141e1](https://github.com/Ironsail-llc/genus-os/commit/68141e1d6cd1da4c3810d77b4b99e6186cff8fc2))
* periodic schedule reconciliation — prevent ghost agents in Helm ([f77e000](https://github.com/Ironsail-llc/genus-os/commit/f77e0003b3da2eb648b11a67fc95c8a39e4331c4))
* plan mode context reset — prevent re-planning on approval ([0002bb1](https://github.com/Ironsail-llc/genus-os/commit/0002bb1eac2bded101993f588b2b3c39b7230fbc))
* plan mode sandwich pattern — prepend constraints before SOUL.md ([1501d9c](https://github.com/Ironsail-llc/genus-os/commit/1501d9c018ed5777770817903049ba2c762fe74b))
* post-implementation review — critical thinking API fix + 12 quality improvements ([8e57363](https://github.com/Ironsail-llc/genus-os/commit/8e573636eadd2b73269b0c2d650b8abe7a7a71d2))
* post-Nightwatch hardening — bootstrap status files + explicit briefing tools ([3b4027a](https://github.com/Ironsail-llc/genus-os/commit/3b4027a04fa9b0ed47cdc0d4325a1752686d4cb7))
* Qwen 3.5 → GLM-5 migration, fix CI failures (mypy + test_setup) ([58ed2fe](https://github.com/Ironsail-llc/genus-os/commit/58ed2fe2161ed2fc0bdd34254f279a1f8d70748e))
* recovery helper spawning in CLI mode — use self.execute() directly ([976ac20](https://github.com/Ironsail-llc/genus-os/commit/976ac20ecd61ebdf925bc3d7746738b169e2432e))
* remove dead moltbot-gateway and triage_worker from health checks and docs ([c03e0e3](https://github.com/Ironsail-llc/genus-os/commit/c03e0e39baae487d6656b231876e10d2635034fd))
* remove duplicate type annotation for mypy strict mode ([f7656e0](https://github.com/Ironsail-llc/genus-os/commit/f7656e059219660ad52dcda08cc75f33f37a3db8))
* remove hard timeout — stall watchdog is primary protection ([452d3d2](https://github.com/Ironsail-llc/genus-os/commit/452d3d2e8c3a84e4946667d4174b5ee8bf7f66cd))
* remove HEARTBEAT_OK pattern from codebase — heartbeats always produce substantive reports ([093742d](https://github.com/Ironsail-llc/genus-os/commit/093742dd91adf1c48a311043f4850727562d1f2a))
* remove Impetus One from bridge health check, move MCP client to engine ([d0deab5](https://github.com/Ironsail-llc/genus-os/commit/d0deab57eaca732010ac09a88c210288463c59d8))
* remove tunnel symlink + gate staging-reset's Tailscale/sync ([#134](https://github.com/Ironsail-llc/genus-os/issues/134)) ([08912b5](https://github.com/Ironsail-llc/genus-os/commit/08912b56080aa4cf24e6cf1b9f1fb9b8b6cde57f)), closes [#131](https://github.com/Ironsail-llc/genus-os/issues/131)
* remove unused type-ignore comment flagged by CI mypy ([86a8e37](https://github.com/Ironsail-llc/genus-os/commit/86a8e379f5ebebe01a86830003ea0685d9dd2728))
* replace hard iteration/budget caps with smart loop control ([6c3ace6](https://github.com/Ironsail-llc/genus-os/commit/6c3ace64f0407239cb1c65a28cb38698adfbac97))
* repo-wide lint cleanup — ruff auto-fixes + per-path ignores ([#6](https://github.com/Ironsail-llc/genus-os/issues/6)) ([621d0fa](https://github.com/Ironsail-llc/genus-os/commit/621d0fa1fa3bfebff7b80a1b0de17a01be0e7d2a))
* requiresHuman task resolution via Telegram + Helm badge + health probes + catch-up scheduling ([6602a25](https://github.com/Ironsail-llc/genus-os/commit/6602a25a7c1c031b01fdb35da8d242867b45d5af))
* resolve 51 Dependabot vulnerabilities in app dependencies ([74a2f59](https://github.com/Ironsail-llc/genus-os/commit/74a2f5966e6b9f9658d89f4a28ed848127ffe04b))
* resolve all CI failures — mypy (74→0 errors) and TypeScript (4→0 errors) ([0a0efaa](https://github.com/Ironsail-llc/genus-os/commit/0a0efaaad344ee58152050163f66966a5adebbcf))
* resolve all CI failures — mypy typecheck + frontend TypeScript ([f678816](https://github.com/Ironsail-llc/genus-os/commit/f678816c4448d34a2f85a9f025cf3aa09a46321c))
* resolve all CI failures — ruff lint, frontend test mocks ([d26fc9f](https://github.com/Ironsail-llc/genus-os/commit/d26fc9f8e5f9356bfd16540163d763a0832513fe))
* resolve all mypy errors across engine, templates, and context ([1def0b0](https://github.com/Ironsail-llc/genus-os/commit/1def0b05040fb0bb38fb0e1865857e3861d4af1b))
* resolve CI failures — mypy types, ruff config, test scoping ([d10077f](https://github.com/Ironsail-llc/genus-os/commit/d10077fa9fbe9d689f94d2d326d7de7f3dc96063))
* resolve computer-use agent tool_use_id orphaning — mixed format, validation, screenshot visibility ([486ffa4](https://github.com/Ironsail-llc/genus-os/commit/486ffa498d7ba87a961cff15dd2ec82271ae0622))
* resolve frontend ESLint errors and TypeScript issues ([e7acba7](https://github.com/Ironsail-llc/genus-os/commit/e7acba78006e4347fbdfa8e510e349baa77d5b1d))
* resolve mypy arg-type errors in browser ref resolution ([dc79858](https://github.com/Ironsail-llc/genus-os/commit/dc798589f4d90200a0cd4304180ac88ca63a31b1))
* resolve mypy errors in setup.py and cli.py ([46c93e7](https://github.com/Ironsail-llc/genus-os/commit/46c93e79b3c944df28a8888c5884216216de4f27))
* resolve mypy errors, fix broken tests, manual ruff fixes ([036dafb](https://github.com/Ironsail-llc/genus-os/commit/036dafbd32d5436fe569056a5c330a74c48a17d1))
* resolve mypy no-any-return in experiment handler ([f9f5c17](https://github.com/Ironsail-llc/genus-os/commit/f9f5c179d363a9021df75c93d057165718517b77))
* resolve mypy type errors and UnboundLocalError in computer use tools ([efb8d88](https://github.com/Ironsail-llc/genus-os/commit/efb8d88106b020c2647315cf59830b9e60cc4b05))
* resolve mypy type errors from enterprise engine upgrade ([1ef255f](https://github.com/Ironsail-llc/genus-os/commit/1ef255f40562cf916cb05adb4a45bdd98ea058fa))
* resolve mypy type errors in adapter system ([4667a19](https://github.com/Ironsail-llc/genus-os/commit/4667a191aa605c7151f38e259a3dfa4a938b8efa))
* resolve mypy type errors in federation sync_status handler ([3e35262](https://github.com/Ironsail-llc/genus-os/commit/3e352629c0fd59e4a08db055dd8adb35b5093705))
* resolve mypy type errors in impetus MCP client ([dab89e1](https://github.com/Ironsail-llc/genus-os/commit/dab89e10368bbfc8659b1b638f6d8ac9e4b4ff50))
* resolve mypy type errors in LLM fallback methods ([d76b53a](https://github.com/Ironsail-llc/genus-os/commit/d76b53aaacb0102ac197cc83900c7c71f9a742e2))
* resolve mypy type errors in mcp_client and ide modules ([8475746](https://github.com/Ironsail-llc/genus-os/commit/84757467f99bae1ca55b4d4e35a9d93713aee1a0))
* resolve mypy typecheck CI failures (ultralytics attr-defined, tui no-any-return) ([14fde55](https://github.com/Ironsail-llc/genus-os/commit/14fde55d7c97b50d4303cc84064a0edb952d0e98))
* resolve pre-existing test failures (16 tests across 3 files) ([936596c](https://github.com/Ironsail-llc/genus-os/commit/936596cec4a4deff1b85939e164ffba280efaae5))
* resolved tasks resurfacing in heartbeat/briefings + Helm resolve button ([638b5c9](https://github.com/Ironsail-llc/genus-os/commit/638b5c9fd5fdef313b0798c03d8075f9b5b7af08))
* restore embedding pipeline — retry/backoff, model contention, timeouts ([aa60e26](https://github.com/Ironsail-llc/genus-os/commit/aa60e26c081ee854eb0c38dbf8c9dfc556285ea9))
* restore infrastructure deleted by Conway+KAIROS+Buddy upgrade ([#62](https://github.com/Ironsail-llc/genus-os/issues/62)) ([ba1a31d](https://github.com/Ironsail-llc/genus-os/commit/ba1a31d7532b60b83bb95d54184ebee0039d9747)), closes [#60](https://github.com/Ironsail-llc/genus-os/issues/60) [#60](https://github.com/Ironsail-llc/genus-os/issues/60)
* restore instance config layer — env files, cron wrapper, CLAUDE.md separation ([bcba061](https://github.com/Ironsail-llc/genus-os/commit/bcba061722333c50e3c5fd49b81e6ddbc742d151))
* restore nightwatch.py and nightwatch_lib.py deleted by PR [#57](https://github.com/Ironsail-llc/genus-os/issues/57) ([97c90d1](https://github.com/Ironsail-llc/genus-os/commit/97c90d1095f95e4d30976ce17172409ed3933837))
* restore runner, 0-sentinel safety_cap/max_iterations, /restart command, import canary, register deepseek-v4-pro + mimo-v2.5-pro ([d69cd34](https://github.com/Ironsail-llc/genus-os/commit/d69cd34a150ad18359925b45f484f31be878c7b4))
* revert timezone from America/Grenada to America/New_York ([01ee6b3](https://github.com/Ironsail-llc/genus-os/commit/01ee6b3b45b061104c1a48e823f22ff52e91b473))
* ruff auto-fix — remove unused imports, sort imports, reformat ([2d1f7ce](https://github.com/Ironsail-llc/genus-os/commit/2d1f7ce8ad3d5651ca440bcb27e64c7e1ba32dce))
* sanitize log inputs to resolve CodeQL py/log-injection alerts ([0b46941](https://github.com/Ironsail-llc/genus-os/commit/0b46941e5e044e1704915609a194cda83d19e949))
* **security:** exclude malicious fastapi 0.136.3 (OSV MAL-2026-4750) ([#133](https://github.com/Ironsail-llc/genus-os/issues/133)) ([a4ddf3d](https://github.com/Ironsail-llc/genus-os/commit/a4ddf3dd2924087b0ed9d83e5a16ce3657510dab)), closes [#131](https://github.com/Ironsail-llc/genus-os/issues/131)
* skip config validation tests in CI where deployment files don't exist ([2a54cc0](https://github.com/Ironsail-llc/genus-os/commit/2a54cc06623a8affdd77c829a9777e51bf00fced))
* stall watchdog gap + split crm-steward into 3 focused agents ([420f9ac](https://github.com/Ironsail-llc/genus-os/commit/420f9acd5e1ed4978ecf1760303d5a8717e9e985))
* switch local generation model from nemotron-3-super to qwen3:32b ([9cbfc30](https://github.com/Ironsail-llc/genus-os/commit/9cbfc30ff62fadedbf00f10935c8fb43f9c21bce))
* switch main agent to Sonnet 4.6 + per-agent temperature control ([45a1033](https://github.com/Ironsail-llc/genus-os/commit/45a1033ea237e035f5701d945e7a2538b9f7e7f7))
* Telegram /model command — correct model IDs and manifest-aware display ([de7a392](https://github.com/Ironsail-llc/genus-os/commit/de7a3925b4bf51ee63852d89338f69a07720352d))
* Telegram file handling + context persistence on failed runs ([00198b1](https://github.com/Ironsail-llc/genus-os/commit/00198b1716d700f72ec38793d0ee66b2ed5ec235))
* Telegram flood control — retry on rate limit instead of silently dropping ([fe2ad97](https://github.com/Ironsail-llc/genus-os/commit/fe2ad97ce9ca13f0292a9a5c382161ded0eb08fb))
* timezone-aware datetimes in vision departure tests ([c6e7396](https://github.com/Ironsail-llc/genus-os/commit/c6e73960c675e9afece052b3b2775debf6c50afd))
* token signature verification across Python versions ([1bb7788](https://github.com/Ironsail-llc/genus-os/commit/1bb7788bfba300a3b5dfb1871eb2d1448dee0237))
* Twilio API key auth — drop account_sid third arg for Standard keys ([25ae3a2](https://github.com/Ironsail-llc/genus-os/commit/25ae3a22459955fd8fbf0711a2030a31b7ea44ce))
* update all repo URLs from Ironsail-Philip to Ironsail-llc ([3d16cad](https://github.com/Ironsail-llc/genus-os/commit/3d16cadcee88ee360e853c3d42ce599a4f97b79d))
* update bridge test for tightened TODO transitions ([03ed5b5](https://github.com/Ironsail-llc/genus-os/commit/03ed5b502dfcc67f70feb65dc5b15926d853f21e))
* update Helm gateway client for OpenClaw 2026.2.19 scope security ([626b27c](https://github.com/Ironsail-llc/genus-os/commit/626b27c657ac3a8114d493ca74332c8bbbad8ad7))
* update test_app_title for Genus OS rebrand ([8a15ae7](https://github.com/Ironsail-llc/genus-os/commit/8a15ae7cdb897ae145a0df40d5abd8ac07ee5e11))
* use developer role for engine-injected context to stop false prompt injection flags ([6c25eb4](https://github.com/Ironsail-llc/genus-os/commit/6c25eb4e7afb4fa112f79116dd6a7ab3c0ce42e4))
* use SKIPPED status for dedup, extract email constant, log guard errors ([624bfb4](https://github.com/Ironsail-llc/genus-os/commit/624bfb45cd3c43948304d0d6a7d5d3a6e3712a46))

### Documentation

* add comprehensive README for the main Robothor repo ([bd7300c](https://github.com/Ironsail-llc/genus-os/commit/bd7300cc447920124db68cc5519dccd6d8922261))
* add onboarding guide and agent builder reference ([6f43f84](https://github.com/Ironsail-llc/genus-os/commit/6f43f84f81352ba1208f7bd2ad6843353b2ad963))
* add system requirements with hardware tiers to README ([22fab27](https://github.com/Ironsail-llc/genus-os/commit/22fab272c0b5a14f57836250b945074a4bb1ba36))
* add weekly SSD backup to cron map ([4d30932](https://github.com/Ironsail-llc/genus-os/commit/4d30932401c3b55021352f4b03ccd2911c289742))
* rebrand Robothor → Genus OS ([854c8bc](https://github.com/Ironsail-llc/genus-os/commit/854c8bcca451da42ab872f43992962e804f2514a))
* refresh README with post-launch features — Engine v2, Nightwatch, Memory v4, sub-agents, voice ([9ceb2fc](https://github.com/Ironsail-llc/genus-os/commit/9ceb2fcf761bb98f35465ab3b862d5d1c052cb75))
* rename business layer to "the Helm" across all references ([2cf5296](https://github.com/Ironsail-llc/genus-os/commit/2cf52968bad2c1c5f462e52124cab40b1be5ba64))
* reposition README for enterprise — security, scalability, governance, federation ([7439cc0](https://github.com/Ironsail-llc/genus-os/commit/7439cc0ef670b08c9c406e648e25fe9cad9d3502))
* rewrite README for current architecture + add health to briefing agents ([50e45df](https://github.com/Ironsail-llc/genus-os/commit/50e45df71fb268a0a9cda9e3125085de10b50e13))
* update quickstart, examples, and public README ([ba96e1f](https://github.com/Ironsail-llc/genus-os/commit/ba96e1ff7712d9cba74f27e39351b0e19b939aa2))
* update README — tool counts, Nightwatch architecture, watchdog, deep reasoning ([d12442f](https://github.com/Ironsail-llc/genus-os/commit/d12442f894c71b37cc078e4ebfbf135b1cb3ccca))
* update README to reflect current project state ([678519d](https://github.com/Ironsail-llc/genus-os/commit/678519d11eb2b53546a9b084733383ae25758e1b))
* update README, ROADMAP, and supporting docs for federation ([b8b161e](https://github.com/Ironsail-llc/genus-os/commit/b8b161eafac77551f1bd26f06cfa3f04da2afa15))

### Code Refactoring

* architectural consistency — unify DAL, centralize URLs, add migration tracking ([aecdab2](https://github.com/Ironsail-llc/genus-os/commit/aecdab2a6fc49631379bc8894a2becbf41994679))
* decompose engine tools.py into package, DRY up runner + scheduler ([d5af6a1](https://github.com/Ironsail-llc/genus-os/commit/d5af6a1c67d88d441d7fa9050fda8f98bdad31c9))
* update all paths from ~/clawd/ to ~/robothor/brain/ ([db6fcfa](https://github.com/Ironsail-llc/genus-os/commit/db6fcfa864d3a6e867d24f27dbe6595c67d69a1e))

### Performance Improvements

* reduce chat latency — parallel warmup, SSE passthrough, lazy dashboard ([98bcf87](https://github.com/Ironsail-llc/genus-os/commit/98bcf87c5c86c489357bf719d83d20722a6acb5b))
* reduce chat latency — parallel warmup, SSE passthrough, lazy dashboard ([beeaafb](https://github.com/Ironsail-llc/genus-os/commit/beeaafb989fbe3eac02e22e0c1b28ac1593ae725))

# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed
- Research schema corrections request strict final JSON, while citation corrections resume tool collection, within the existing repair and spending limits.
- Native scouting and research defer provider final-answer formatting while tools remain available, permitting further page reads; final schema/source validation and ordinary agent behavior remain enforced.
- Scouts explain empty batches when searches returned source URLs; durable discovery receipts retain the reason for operator review.
- New research captures expose separate paragraph references so selecting a business heading does not also quote adjacent reviews; saved captures retain their original versioned boundaries during recovery.
- Bounded native search can fund existing Brave API requests at the current published Search rate, with per-attempt reservations and auditable estimates; unavailable pricing or funding falls back without an unfunded API call.
- Scouts refine degraded search results with bounded distinct queries before returning a candidate batch or empty result.
- Native scouts must search before answering, return a validated candidate batch and retain observed source URLs; plain search arguments and invented domains cannot create leads.
- Planning and verification honor per-agent provider routing before funded requests; qualification timeouts retain their cost-reconciliation diagnostic instead of being labeled invalid assessments.
- Configured sales qualifier agents independently assess captured passages before code calculates scores. Version-bound checkpoints preserve original researcher claims, reject stale assessments and prevent legacy scores from bypassing the new review stage.
- Native research selects engine-issued captured-passage references; Genus materializes exact CRM quotations and verifies selections again during recovery. Rendered pages receive the same untrusted-content boundary as fetched pages.
- Research citation feedback identifies invalid evidence fields and distinguishes unread URLs from non-verbatim excerpts without replaying untrusted text as instructions.
- Mandatory workflow tool turns omit final-answer JSON formatting until the required tool runs, avoiding competing tool-call and answer contracts. Final dossier schema and source validation remain enforced.
- Funded model calls advance through the configured fallback chain when no eligible endpoint remains, including shared worker route exclusions. Streaming and auxiliary calls follow the same rule; exhausted funding and unpriced features remain fatal.

### Changed
- **Behavior change** — Forward thread planner (`thread_planner.py`) is now **on by default**. Previously gated by `ROBOTHOR_PLANNER_ENABLED=1`; from the task-system stabilization, the variable defaults to `"1"` and only `ROBOTHOR_PLANNER_ENABLED=0` disables it. Operators who want the old off-by-default behavior must set the env explicitly.
- `crm_tasks.autonomy_budget` is now validated at write time via `robothor.engine.autonomy.validate_budget`. Malformed budgets (negative caps, unknown verdicts, extra top-level keys) cause `create_task` / `update_task` to return `{"error": reason}` instead of silently degrading the planner.
- `approve_task` and `reject_task` now reset `crm_tasks.escalation_count` to 0 — operator engagement closes the escalation tally rather than letting it grow forever.
- Rebranded project from "Robothor" to "Genus OS". Robothor remains the name of Philip's personal AI instance. Python package name (`robothor`), directory structure, env vars, and systemd services are unchanged.

### Added
- `robothor.engine.autonomy.validate_budget(budget)` — pure validator for the JSONB `autonomy_budget` shape. Used by the CRM DAL.
- `docs/TASK_HISTORY_KIND.md` — canonical enum of `crm_task_history.metadata.kind` values; backed by a `NOT VALID` CHECK constraint in migration 067 and a meta-test that fails CI on drift.
- `crm/migrations/067_task_history_kind_schema.sql` — adds `question_resolved_at` / `question_resolved_by` columns on `crm_tasks` and the metadata-kind CHECK constraint on `crm_task_history`.
- `scripts/audit_autonomy_budgets.py` — read-only diagnostic that flags pre-existing tasks whose `autonomy_budget` would fail the new validator. Run before promoting migration 067's constraint from `NOT VALID` to validated.
- Prometheus metrics for the thread planner: `robothor_planner_actions_total{action,tenant}` and `robothor_planner_run_duration_seconds{tenant}`. See `docs/PLANNER_OBSERVABILITY.md`.
- Structured log events `planner.run_complete` (INFO, per-beat) and `planner.action.refused` (WARNING, per refused plan). All instrumentation wrapped in `contextlib.suppress(Exception)` so observability never breaks the lifecycle.
- Gateway unification — OpenClaw source as git subtree with `robothor gateway` CLI
- Gateway manager package (`robothor/gateway/`) — build, process, config gen, migrate
- YAML-first agent manifests (`docs/agents/`) with `validate_agents.py`
- Agent task coordination — state machine (TODO → IN_PROGRESS → REVIEW → DONE) with SLA tracking
- Review workflow with approve/reject, history tracking, and agent notifications
- Multi-tenancy with tenant-scoped data isolation across all CRM tables
- Bridge service — CRM API with 9 routers, RBAC middleware, tenant isolation
- Event bus — 7 Redis Streams with standard envelopes, consumer groups, and RBAC
- Agent RBAC — per-agent capability manifests (tools, streams, endpoints)
- The Helm — Next.js 16 live dashboard with chat, task board, event streams
- Service registry with topology sort and health-gated boot orchestration
- Audit logging with typed events and telemetry table
- SOPS + age secrets management with cron/systemd wrappers
- Vision module — YOLO detection, InsightFace recognition, pluggable alerts
- CRM module — people, companies, notes, tasks, validation, blocklists, merge
- Memory system — facts, entities, blocks, lifecycle, conflicts, tiers, ingestion
- RAG pipeline — search, rerank, context assembly, web search, profiles
- MCP server with 44 tools for memory, CRM, vision
- Config system with env-based validation and interactive setup wizard
- Database connection factory with pooling
- CI pipeline with ruff, mypy, and pytest on Python 3.11/3.12/3.13
