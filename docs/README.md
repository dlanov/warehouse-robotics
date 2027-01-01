# Documents

Start here when you look for something. You do not need to read all of this to contribute: [CONTRIBUTING.md](../CONTRIBUTING.md#your-first-contribution) has five steps, and an issue names the files that it is about.

## Common questions

| Question | Document |
|---|---|
| How do I make my first change? | [Contributing](../CONTRIBUTING.md#your-first-contribution) |
| What works today, and what is only simulated? | [Implementation status](engineering/IMPLEMENTATION_STATUS.md) |
| What can I work on? | [Roadmap](../ROADMAP.md#pick-something-to-work-on) |
| When is a step of the plan done? | [Development roadmap](engineering/DEVELOPMENT_ROADMAP.md) |
| How do the parts fit together? | [System architecture](architecture/SYSTEM_ARCHITECTURE.md) |
| Which API routes and web pages exist? | [Web interfaces and API](architecture/WEB_INTERFACES_AND_API.md) |
| Why was something decided? | [Decision records](architecture/ARCHITECTURE_DECISION_RECORDS.md) |
| What changed recently? | [Changelog](../CHANGELOG.md) for users, [work progress](WORK_PROGRESS.md) for details |
| Which defects are known? | [Known gaps](../CHANGELOG.md#known-gaps) and the [open issues](https://github.com/valtoryn/warehouse-robotics/issues) |

## By part of the software

| Part | Documents |
|---|---|
| Facility maps, orders, robots | [Facility and fleet layer](architecture/FACILITY_AND_FLEET_LAYER.md) · [Order fulfillment](engineering/ORDER_FULFILLMENT.md) · [Order orchestration](engineering/ORDER_ORCHESTRATION_PHASE7.md) |
| Traffic and failures | [Traffic coordination](engineering/TRAFFIC_COORDINATION.md) · [Task reassignment](engineering/TASK_REASSIGNMENT.md) · [Fault recovery](engineering/FAULT_RECOVERY.md) |
| Battery and health | [Charging](engineering/CHARGING_SCHEDULING.md) · [Energy](engineering/ENERGY_MANAGEMENT_PHASE6.md) · [Robot health](engineering/PREDICTIVE_HEALTH.md) |
| Numbers and forecasts | [Fleet intelligence](engineering/FLEET_INTELLIGENCE.md) · [Simulation benchmark](engineering/DIGITAL_TWIN_ANALYTICS.md) · [Several warehouses](engineering/MULTI_WAREHOUSE_DIGITAL_TWIN.md) · [Operations and SLA](engineering/ENTERPRISE_OPERATIONS_AND_SLA.md) · [Forecasts](engineering/PREDICTIVE_WAREHOUSE_INTELLIGENCE.md) |
| Robot description and modules | [Modularity](architecture/MODULARITY_SPECIFICATION.md) · [Reference robot](engineering/REFERENCE_ROBOT_SPECIFICATION.md) · [Requirements](architecture/PRODUCT_REQUIREMENTS.md) |
| Drives and hardware | [Hardware abstraction](architecture/HARDWARE_ABSTRACTION.md) · [Hardware integration](engineering/HARDWARE_INTEGRATION_AND_HIL.md) · [CAN bench](engineering/CAN_BENCH_VALIDATION.md) · [Bench bring-up](engineering/DRIVE_BENCH_BRINGUP_RUNBOOK.md) |
| VDA 5050 | [Conformance research](research/10-vda5050-conformance.md) · [Test with a live system](engineering/VDA5050_LIVE_INTEROP.md) |
| Evidence and safety | [Validation strategy](engineering/VALIDATION_STRATEGY.md) · [Fault reactions](engineering/FAULT_REACTION_MATRIX.md) · [Safety track](engineering/SAFETY_CERTIFICATION_TRACK.md) |
| Running a server | [Deployment and rollback](engineering/DEPLOYMENT_AND_ROLLBACK.md) |
| Procedures, plans and other documents | [Language, runtime, and migration strategy](architecture/LANGUAGE_AND_RUNTIME_STRATEGY.md) · [Technology decisions — Valtoryn platform](architecture/TECHNOLOGY_DECISIONS.md) · [Acceptance scenarios — traffic coordination under plan/reality drift](engineering/ACCEPTANCE_SCENARIOS.md) · [Decision gates — evidence record](engineering/DECISION_GATES.md) · [Dependency compatibility matrix](engineering/DEPENDENCY_MATRIX.md) · [E3 campaign plan — physical vehicle validation (issue #21)](engineering/E3_CAMPAIGN_PLAN.md) · [VS-1 — E3 threshold and site-validation protocol](engineering/E3_THRESHOLD_PROTOCOL.md) · [Ecosystem certification program and autonomy closure gate](engineering/ECOSYSTEM_CERTIFICATION_PROGRAM.md) · [Field operations runbook and continuous improvement loop](engineering/FIELD_OPERATIONS_RUNBOOK.md) · [Fleet-scale and multi-site readiness](engineering/FLEET_SCALE_AND_MULTI_SITE.md) · [Hardware interface specification — Valtoryn platform](engineering/HARDWARE_INTERFACE_SPECIFICATION.md) · [Public interface versioning and compatibility policy (`v1.0` preparation)](engineering/INTERFACE_COMPATIBILITY_POLICY.md) · [Production hardening specification](engineering/PRODUCTION_HARDENING.md) · [Residual gap register (pre-`v1.0` scope boundary)](engineering/RESIDUAL_GAP_REGISTER.md) · [Simulation requirements — Valtoryn platform](engineering/SIMULATION_REQUIREMENTS.md) · [E4 site pilot — protocol and evidence gate](engineering/SITE_PILOT.md) · [`v1.0` release criteria and evidence-mapping policy](engineering/V1_RELEASE_CRITERIA.md) |

## Folders

| Folder | Contents |
|---|---|
| `architecture/` | How the system is built, requirements and decisions |
| `engineering/` | Status, roadmap, one document for each part, procedures, audits |
| `research/` | Research notes 01 to 14, with sources in [the register](references/SOURCES.md) |
| `archive/` | Old plans and logs. Not valid any more |

Five reports in this folder describe additions of December 2026 at the time of their merge: inventory ([8](PHASE_8_IMPLEMENTATION_REPORT.md)), self-optimization ([10](PHASE_10_IMPLEMENTATION_REPORT.md)), coordination of several agents ([11](PHASE_11_IMPLEMENTATION_REPORT.md)), deployment ([12](PHASE_12_IMPLEMENTATION_REPORT.md)) and the hardware layer ([13](PHASE_13_IMPLEMENTATION_REPORT.md)). **Their phase numbers are not the phases of the roadmap.** What is true now is in the implementation status.

## Audits

- [1 January 2027](engineering/QA_AUDIT_2027-01-01.md): the newest one
- [25 December 2026](engineering/QA_AUDIT_2026-12-25.md), with a log of what was solved
- [Repository quality](engineering/REPO_QUALITY_AUDIT.md), December 2026
