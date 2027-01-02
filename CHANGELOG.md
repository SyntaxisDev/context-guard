# Changelog

## [0.9.0](https://github.com/SyntaxisDev/context-guard/compare/v0.8.0...v0.9.0) (2027-01-02)


### Features

* **briefs:** let agents browse a project's BRIEFs by meaning ([#113](https://github.com/SyntaxisDev/context-guard/issues/113)) ([93c4c47](https://github.com/SyntaxisDev/context-guard/commit/93c4c47104b6d0d5948dcb2d26705d56d89affef))
* **opencode:** package the OpenCode plugin for native installation ([#102](https://github.com/SyntaxisDev/context-guard/issues/102)) ([e108391](https://github.com/SyntaxisDev/context-guard/commit/e108391dbc6f607737d782a1aa387a4697584e3c))
* **opencode:** support OpenCode as a runtime ([#101](https://github.com/SyntaxisDev/context-guard/issues/101)) ([30ca49b](https://github.com/SyntaxisDev/context-guard/commit/30ca49b33defc378191ee9e21cbcd6e32f337370))


### Bug Fixes

* **install:** explain that --home does not override runtime directory variables ([#97](https://github.com/SyntaxisDev/context-guard/issues/97)) ([bd38830](https://github.com/SyntaxisDev/context-guard/commit/bd388304e0480a707c50c766b2bf62a8e731152d))
* **install:** let uninstall finish when an installed AGENTS.md became a link ([#108](https://github.com/SyntaxisDev/context-guard/issues/108)) ([47bc7bd](https://github.com/SyntaxisDev/context-guard/commit/47bc7bd1adbbe094079f1c62b0a43b7e84704c24))


### Code Refactoring

* **core:** let one observation report several tool calls ([#100](https://github.com/SyntaxisDev/context-guard/issues/100)) ([30ffb92](https://github.com/SyntaxisDev/context-guard/commit/30ffb9201a44cf6d9e702248500de2625f44f93a))

## [0.8.0](https://github.com/SyntaxisDev/context-guard/compare/v0.7.0...v0.8.0) (2026-12-29)


### ⚠ BREAKING CHANGES

* **policy:** the `thresholds.*` settings are replaced by `reminders.growth_tokens` and `reminders.compaction_fraction`, and events carry `reminder` instead of `tier`.
* the `handoff` skill, the `handoff_*` settings, `paths.handoff_dir` and the refresh at the end of a turn are removed. Files in `~/.context-guard/handoffs` stay where they are and nothing reads them.
* **policy:** the thresholds.block_fraction and thresholds.block_cap settings, the block and resend events and the prompt_block capability are removed; context size no longer blocks a prompt.

### Features

* **briefs:** add the BRIEF store and its command ([#81](https://github.com/SyntaxisDev/context-guard/issues/81)) ([6f0bc2d](https://github.com/SyntaxisDev/context-guard/commit/6f0bc2df5b82fb6b4148b0b9411e2930d8930f8b))
* **policy:** simplify context reminders ([#83](https://github.com/SyntaxisDev/context-guard/issues/83)) ([4916f5b](https://github.com/SyntaxisDev/context-guard/commit/4916f5b074993519405112916507c7ef1d3c7bb8))
* **policy:** stop blocking prompts because of context size ([#79](https://github.com/SyntaxisDev/context-guard/issues/79)) ([dbcae6a](https://github.com/SyntaxisDev/context-guard/commit/dbcae6a854c1f4c171cf311759b41e3f0faed3bd))
* replace handoffs with BRIEFs ([#82](https://github.com/SyntaxisDev/context-guard/issues/82)) ([5f6f484](https://github.com/SyntaxisDev/context-guard/commit/5f6f484e44c76bdd09829e1a8371ea29b31fe3a1))


### Bug Fixes

* **access:** quote the offered command and keep strings that hold the marker ([#90](https://github.com/SyntaxisDev/context-guard/issues/90)) ([aa89c3a](https://github.com/SyntaxisDev/context-guard/commit/aa89c3a94506e40c7109f1d14b4aaee9ae8acd60))
* **briefs:** keep the BRIEF store independent of the working directory ([#91](https://github.com/SyntaxisDev/context-guard/issues/91)) ([5b7e774](https://github.com/SyntaxisDev/context-guard/commit/5b7e7749b7d3439105dd57a906863441dffdaa60))


### Code Refactoring

* **access:** give BRIEF access one implementation ([#89](https://github.com/SyntaxisDev/context-guard/issues/89)) ([42f009f](https://github.com/SyntaxisDev/context-guard/commit/42f009f0e3680f27ab3964670ef7279864f200e6))
* **briefs:** share one store across runtimes ([#88](https://github.com/SyntaxisDev/context-guard/issues/88)) ([44b4c8c](https://github.com/SyntaxisDev/context-guard/commit/44b4c8ccd1bc09d4305399af3d27442acf663082))
* **briefs:** simplify activity tracking and uninstall ([#85](https://github.com/SyntaxisDev/context-guard/issues/85)) ([1e26504](https://github.com/SyntaxisDev/context-guard/commit/1e26504e73d8cfea17c98e3430dc58de40dbd39d))

## [0.7.0](https://github.com/SyntaxisDev/context-guard/compare/v0.6.0...v0.7.0) (2026-12-27)


### ⚠ BREAKING CHANGES

* **orchestration:** `tiers` and the role settings have no effect. An existing entry in the user's `config.json` is ignored and stays there.
* **install:** installs and plugins no longer provide the scout, investigator, reviewer, implementer and runner agents. A script install, or `instructions.py install` for plugins, removes the unedited ones an earlier version set up; edited files stay and are reported.
* **orchestration:** the `delegation` skill no longer routes work to the shipped role agents or lists model tiers.
* **orchestration:** `subagent_budget` and `subagents.silence_minutes` have no effect. Existing user settings are left in place.
* the `runner`, `classifier` and `calibration` settings no longer have any effect, and session and compaction context no longer lists reports under `handoffs/pending/`. Existing user files and settings are left in place.

### Features

* **install:** stop installing role agents and retire installed ones ([#74](https://github.com/SyntaxisDev/context-guard/issues/74)) ([49ab728](https://github.com/SyntaxisDev/context-guard/commit/49ab728e5069edf74620f7d834b06d8b904ccbdb))
* **orchestration:** guide delegation by task, model and effort ([#73](https://github.com/SyntaxisDev/context-guard/issues/73)) ([b6f6773](https://github.com/SyntaxisDev/context-guard/commit/b6f6773c0819dec8820ca20dc0399e3d176401eb))


### Code Refactoring

* **orchestration:** remove roles, tiers and their settings ([#75](https://github.com/SyntaxisDev/context-guard/issues/75)) ([340e8d4](https://github.com/SyntaxisDev/context-guard/commit/340e8d44027f8c5aed2b33b720c4de2a8479f00e))
* **orchestration:** remove subagent budgets and silence tracking ([#72](https://github.com/SyntaxisDev/context-guard/issues/72)) ([8df448c](https://github.com/SyntaxisDev/context-guard/commit/8df448cc6810ff7c1cb96ac6b3907224f7fa53b5))
* remove the optional runner ([#71](https://github.com/SyntaxisDev/context-guard/issues/71)) ([090834b](https://github.com/SyntaxisDev/context-guard/commit/090834b96ae1477c88f210c95d833cff5a5b2a4c))
* rename the Claude Code page so agents do not load it as instructions ([#76](https://github.com/SyntaxisDev/context-guard/issues/76)) ([6e1467d](https://github.com/SyntaxisDev/context-guard/commit/6e1467d07931f39cfb74e7955595e3a2fdb95562))

## [0.6.0](https://github.com/SyntaxisDev/context-guard/compare/v0.5.0...v0.6.0) (2026-12-26)


### ⚠ BREAKING CHANGES

* **orchestration:** hooks no longer inject the orchestration policy at session start, and packages no longer ship a policy file. Plugin users run the offered instructions command to get persistent guidance.

### Features

* **orchestration:** deliver persistent guidance through one native instruction entry ([#67](https://github.com/SyntaxisDev/context-guard/issues/67)) ([5cdfdba](https://github.com/SyntaxisDev/context-guard/commit/5cdfdba327c01970bc280cef4646ff3dc0f29f3f))

## [0.5.0](https://github.com/SyntaxisDev/context-guard/compare/v0.4.0...v0.5.0) (2026-12-25)


### Features

* **engineering:** add investigation, design, verification and review skills ([#62](https://github.com/SyntaxisDev/context-guard/issues/62)) ([e5dc9f8](https://github.com/SyntaxisDev/context-guard/commit/e5dc9f81f06ac78e1993426bd79f1c4e5a17b7ec))

## [0.4.0](https://github.com/SyntaxisDev/context-guard/compare/v0.3.0...v0.4.0) (2026-12-23)


### ⚠ BREAKING CHANGES

* the `cursor` runtime, its hooks, runner and plugin are removed, and `grok` installs only native rules, skills and agents for the `grok` CLI. Uninstall `cursor` with the previous version first; `runtimes.cursor` in user configuration no longer has any effect.
* **config:** `--set` no longer works with install, uninstall, doctor or status; use `config set`.
* **install:** install, uninstall and update no longer accept --force and no longer write backups.
* **install:** install manifests are replaced by `installation.json`; installs made by earlier versions must be uninstalled with those versions and installed again, and Copilot script role agents are renamed to `context-guard-<role>`.

### Features

* **config:** add config list, get, set and unset and remove install-time --set ([#52](https://github.com/SyntaxisDev/context-guard/issues/52)) ([76f27f7](https://github.com/SyntaxisDev/context-guard/commit/76f27f7acf6641c7cca3e6d4874004bf72a4b8e9))
* **engineering:** establish authoritative engineering foundations ([#40](https://github.com/SyntaxisDev/context-guard/issues/40)) ([546c111](https://github.com/SyntaxisDev/context-guard/commit/546c11153a2412c3c12f443217d24d23b73640c9))
* **install:** install the engineering foundations through native instructions on every runtime ([#51](https://github.com/SyntaxisDev/context-guard/issues/51)) ([a477bda](https://github.com/SyntaxisDev/context-guard/commit/a477bdab3cbdac4bae3e3af1d1b9a4e3f107cf87))


### Bug Fixes

* **install:** grant Claude Code read access to the installed engineering foundations ([#53](https://github.com/SyntaxisDev/context-guard/issues/53)) ([38050eb](https://github.com/SyntaxisDev/context-guard/commit/38050eb5d9069b32300e2852aa70cc53dd8743a4))
* **install:** retire clearly owned resources on removal and drop backups and --force ([#50](https://github.com/SyntaxisDev/context-guard/issues/50)) ([93589ca](https://github.com/SyntaxisDev/context-guard/commit/93589ca14301ac4d8fc78fc43fdd5bc2e7363fe7))


### Code Refactoring

* **install:** replace install manifests with one installation record ([#44](https://github.com/SyntaxisDev/context-guard/issues/44)) ([701f919](https://github.com/SyntaxisDev/context-guard/commit/701f9199901a213a64fc2292d56383f713a1330d))
* replace the Cursor adapter with a native Grok adapter ([#54](https://github.com/SyntaxisDev/context-guard/issues/54)) ([6c01094](https://github.com/SyntaxisDev/context-guard/commit/6c0109417ccf7a4bd88d2c1dd3bd0170ff3bdeb3))

## [0.3.0](https://github.com/SyntaxisDev/context-guard/compare/v0.2.1...v0.3.0) (2026-12-20)


### Features

* **kit:** discover and install published releases ([621a19b](https://github.com/SyntaxisDev/context-guard/commit/621a19bade5baa7f78c22caf61fc18e88bc2221b)), refs [#28](https://github.com/SyntaxisDev/context-guard/issues/28)

## [0.2.1](https://github.com/SyntaxisDev/context-guard/compare/v0.2.0...v0.2.1) (2026-12-20)


### Bug Fixes

* **copilot:** report accurately whether a disabled install retired its grant ([#24](https://github.com/SyntaxisDev/context-guard/issues/24)) ([2b7548f](https://github.com/SyntaxisDev/context-guard/commit/2b7548f7e1aad1715b510ff3597dd2507d5319bf))
* **copilot:** respect handoff_access in the access helper and document its limits ([#15](https://github.com/SyntaxisDev/context-guard/issues/15)) ([b0dfbb8](https://github.com/SyntaxisDev/context-guard/commit/b0dfbb8f0b0f81a816564aee97b612f41cfa6e86))
* **cursor:** let the sandboxed shell write handoffs in SDK runs ([#17](https://github.com/SyntaxisDev/context-guard/issues/17)) ([a63e4e6](https://github.com/SyntaxisDev/context-guard/commit/a63e4e6c22cdda93f38fbaff0d1cce9c2bab9fb7))
* **handoff:** correct first-save naming and project-aware retrieval ([#23](https://github.com/SyntaxisDev/context-guard/issues/23)) ([5be315b](https://github.com/SyntaxisDev/context-guard/commit/5be315b07906f84492ebf1d753cbfd1129c4c1b7))
* **handoff:** read a handoff's workspace only from its header field ([#26](https://github.com/SyntaxisDev/context-guard/issues/26)) ([cd774ea](https://github.com/SyntaxisDev/context-guard/commit/cd774ea639024c7f5fc0e8f45a2c5a711bdd9670))
* **install:** keep handoff grants revocable and fail closed on a corrupt config ([#25](https://github.com/SyntaxisDev/context-guard/issues/25)) ([c17eeef](https://github.com/SyntaxisDev/context-guard/commit/c17eeef7fc7010d5146b68e6db1f3a523f947f31))
* **kit:** update only script-installed runtimes, not auxiliary manifests ([#29](https://github.com/SyntaxisDev/context-guard/issues/29)) ([3a2e6a4](https://github.com/SyntaxisDev/context-guard/commit/3a2e6a4841aa7dda881996475eef37e3cbe625f5))


### Code Refactoring

* **genie:** remove the unreachable runner invocation ([#16](https://github.com/SyntaxisDev/context-guard/issues/16)) ([529e563](https://github.com/SyntaxisDev/context-guard/commit/529e5633ea774db6ffcce9f67dc8ee33327bfebe))

## [0.2.0](https://github.com/SyntaxisDev/context-guard/compare/v0.1.0...v0.2.0) (2026-12-06)


### ⚠ BREAKING CHANGES

* **package:** Genie uses the context-guard-genie identity. Per-runtime marketplace archives are replaced by one combined marketplace archive.

### Features

* **package:** distribute every runtime from one marketplace branch ([#11](https://github.com/SyntaxisDev/context-guard/issues/11)) ([4039448](https://github.com/SyntaxisDev/context-guard/commit/40394481dfa91a9d3356162c21f42b22d016d187))


### Bug Fixes

* **package:** exclude development state from packages and automate releases ([#9](https://github.com/SyntaxisDev/context-guard/issues/9)) ([440663b](https://github.com/SyntaxisDev/context-guard/commit/440663b647aab6857f970fccb28556bdda03f64e))
