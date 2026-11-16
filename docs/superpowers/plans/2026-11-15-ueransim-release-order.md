# UERANSIM release-order fix

Goal: defer normal UE-originated re-registration until prior RRC release is handled.
Use the existing feature branch; preserve running containers. Pin upstream v3.2.7 commit.
1. Add and run regression tests covering accept-before-release, release-before-accept, missing release and initial attach.
2. Add a small release gate and integrate it in NAS accept, release and registration paths. Preserve T3511 and invalid-state handling.
3. Package as a patch and independent UE/CLI Docker image; build-time tests and syntax checks.
4. Document explicit container replacement, diagnostic loop and rollback. Live validation remains required.
