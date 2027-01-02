# Hardware Readiness, Safety Architecture, and Physical Validation Assessment

> **Status:** Software-side implementation, unit tests, and virtual-CAN / simulated
> validation only. **No physical robot, CAN drive, IMU, LiDAR, BMS, or
> independent safety controller has been physically validated or safety-certified.**
> Do not operate hardware near people or property on the basis of this repository.

## 1. Language and Technology Selection

All improvements in this update use **Python 3.10+** (standard library plus the
repository's already-pinned `PyYAML` and `jsonschema` packages) with no new
dependencies and no unnecessary rewrites of working C++ / ROS 2 Jazzy packages.

Reasons:
- Reuses `valtoryn_drive`, `valtoryn_facility`, `valtoryn_lifecycle`,
  `valtoryn_safety`, and `valtoryn_tooling` directly.
- Preserves exact dependency pins in `requirements*.txt`.
- Enables deterministic offline and virtual-CAN testing on Windows, Linux, and CI.
- Leaves the existing C++ `ros2_control` client (`valtoryn_diff_drive`) and
  ROS 2 Jazzy launch/config packages intact and compatible.

## 2. Physical Hardware Readiness & Compatibility Assessment

| Subsystem | Standard Interface | Current Status | Physical Requirement / Gap |
|---|---|---|---|
| Motor controllers | CiA 402 (RPDO1/TPDO1/TPDO2/SDO/NMT/EMCY) | Virtual hardware validated | Real drive model, vendor EDS replacing `model: unconfigured` (`config/drives/ref-amr-diff-v1.yaml`), SocketCAN adapter, bench run (`#18`) |
| Joint naming | `ros2_control` <-> drive EDS | Known mismatch | `config/drives/ref-amr-diff-v1.yaml` uses `wheel_left`/`wheel_right`, while `tools/gen_urdf.py` emits `wheel_left_joint`/`wheel_right_joint` (flagged by `tools/check_hardware_profile.py`) |
| IMU | `sensor_msgs/msg/Imu` (`/imu/data`) | Implemented (evaluator + stream checks) | Physical IMU driver, mounting calibration, real Allan-variance log (`#19`) |
| LiDAR (2D) | `sensor_msgs/msg/LaserScan` (`/scan`) | Simulation validated | Physical LiDAR driver; `/scan_rear` not yet wired into Nav2 costmap |
| Wheel encoders | `ros2_control` / TPDO1 `0x6064`/`0x606C` | Virtual hardware validated | Physical encoder resolution/scaling verification and UMBmark (`AT-ODO-01`) |
| Cameras | `sensor_msgs/msg/Image` / `PointCloud2` | Not yet implemented (physical) | Camera driver and URDF sensor definition pending |
| Battery / BMS | `sensor_msgs/msg/BatteryState` | Software contract only | Physical BMS driver (`DriveDaemonTcpDriver.read_battery_soc()` returns `None` rather than fabricating data) |
| Emergency stop / STO | Hardwired dual-channel circuit + read-only `SafetyStatus` | L0 software groundwork only | Independent safety controller outside ROS (`#20`); **not certified** |
| Odometry & localization | `/diff_drive_controller/odom`, AMCL, SLAM Toolbox | Simulation validated | Physical ground-truth E3 run (`#21`) and EKF tuning |
| Lifecycle supervision | ROS 2 lifecycle services + `/diagnostics` | Unit tested | `refresh_states()` and monotonic clock heartbeats added (`#281`); ROS 2 runtime test runs in CI Jazzy job |

## 3. CANopen and CiA 402 Improvements

- Added `CiA402State.FAULT_REACTION_ACTIVE` (`0x000F`) and corrected
  `decode_statusword()` so `FAULT_REACTION_ACTIVE` is no longer misclassified as
  `FAULT`.
- Added `VALID_CIA402_TRANSITIONS`, `is_valid_cia402_transition()`, and
  `evaluate_controlword_transition()` covering all 8 CiA 402 states.
- Added `strict_transitions: bool = False` and `complete_fault_reaction()` to
  `VirtualCiA402Drive`, plus standard 8-byte CiA 301 EMCY reset emission
  (`0x0000`) on fault reset.
- Extended `PhysicalCiA402Drive` with PDO freshness (`tpdo1_age`, `tpdo2_age`,
  `pdo_ok`), `is_operational`, `sdo_errors`, `emcy_count`, `last_emcy_code`,
  `last_fault_reason`, `reset_fault()`, bounded `reconnect()`, and
  `diagnostics()`.
- Added `discover_can_nodes()` probing `0x1018:01`/`02` on both
  `VirtualCanBus` and `SocketCanBus`.

## 4. Safety Architecture & Hardware Boundaries

- Application control (fleet coordinator, Nav2, `valtoryn_drive` daemon) is
  separated from safety-critical functions.
- `RobotHardwareAdapter.verify_safety_boundary()` confirms `ESTOP` and
  `SHUTDOWN` commands are never blocked even when communication is unhealthy,
  battery is unavailable, or required sensors fail, and explicitly reports
  `safe_for_unsupervised_motion: false` until independent hardware safety
  verification is externally documented.
- `FaultDetector` defines explicit hardware fault categories
  (`MOTOR_CONTROLLER_DISCONNECT`, `CAN_COMMUNICATION_FAILURE`, `IMU_FAILURE`,
  `LIDAR_FAILURE`, `ENCODER_FAILURE`, `BATTERY_TELEMETRY_LOSS`,
  `CONTROLLER_FAILURE`, `UNEXPECTED_SHUTDOWN`). Safety-critical hardware faults
  refuse automatic clearing without `authorized=True`.
- `LifecycleSupervisor` now uses monotonic clock timestamps (`time.monotonic()`)
  and `refresh_states()` (invoked by `RosLifecycleSupervisorNode._on_timer()`)
  so unreachable critical nodes transition to `ERROR`.

## 5. IMU Evaluation, Acceptance Framework, and Benchmarks

- Reusable sensor validator: `src/valtoryn_facility/valtoryn_facility/sensor_validation.py`
  and CLI `tools/evaluate_imu.py` (reuses `tools/allan_variance.py`).
- Structured acceptance framework: `tools/run_acceptance_checks.py`
  (virtual equivalents executed deterministically; physical tests marked
  `requires_physical_hardware`).
- Repeatable virtual-CAN/software benchmark:
  `tools/benchmark_hardware_readiness.py` (honestly labeled
  `virtual_can_and_software_only`; never reports fabricated physical timings).

## 6. Security and Configuration Protection

- Physical CAN bus access stays fail-closed behind
  `--allow-unvalidated-physical-bus` and `--allow-placeholder-eds`.
- `VALTORYN_PROFILE=hardware` rejects virtual CAN buses.
- No secrets, credentials, or private hardware keys are committed.
- `DriveDaemon` binds to loopback by default and bounds line length, clients,
  and idle timeouts.

## 7. Remaining Physical Validation Blockers

- Real motor drive, vendor EDS, SocketCAN bench run (`#18`).
- Physical IMU integration and Allan-variance log (`#19`).
- Independent safety-domain hardware and STO verification (`#20`).
- Physical E3 vehicle measurements (`#21`) and E4 site pilot (`#22`).
- Measured F-dimension thresholds (`#23`).
- Alignment of `config/drives/ref-amr-diff-v1.yaml` joint names with URDF
  before physical `ros2_control` bring-up.
