# docker-eNMS modernization roadmap

## Scope
Maintain docker-eNMS as a stable, secure, backward-compatible distribution of eNMS. Preserve existing functionality, supported deployment configuration and database behavior, GPLv3 notices, copyrights, and source attribution. Track inherited and third-party licenses. Prefer small, reversible changes and draft PRs. No rebranding, major redesign, or experimental features in this repository. Do not merge into `develop` or `public`, release, remove functionality, or deploy without explicit owner approval.

## Baseline: Python 3.12
[PR #25](https://github.com/SaneiSaya/docker-eNMS/pull/25) merged into `develop` at `bb3e9cc`. [PR CI run #42](https://github.com/SaneiSaya/docker-eNMS/actions/runs/47979455408) covered the legacy MariaDB application upgrade. [Post-merge CI run #43](https://github.com/SaneiSaya/docker-eNMS/actions/runs/47984557936) rebuilt both images, reran the regression checks, and audited their Python packages. The legacy upgrade fixture runs on pull requests only. Neither run validates a production deployment.

| Area | Verified in CI | Not yet verified |
| --- | --- | --- |
| Runtime and data | Both Python 3.12 images, Compose syntax, package consistency, fresh SQLite and MariaDB 10.5 startup, and retention of selected legacy MariaDB records | Deployment overlays, complete application data, database-engine upgrade and backup/restore |
| Authentication and access | Local login and logout, rejected login, limited-group RBAC, mock LDAP and proxy accept/reject, and local LDAP/LDAPS transport including trusted CA, untrusted CA and hostname mismatch | Live directory/provider integrations and broader API and object-level roles |
| Scheduling | Cron and interval callbacks, pause/resume/delete, one-time execution, and persistence of a cron job across restart with the SQLite fixture | Persistence against configured deployment storage, time zones and daylight-saving boundaries |
| Execution | Persisted Python-to-Ansible workflow on localhost, legacy skip-value compatibility, and a mocked shell adapter | Full shell workflow, failure branches, timeouts, cancellation and permissions |
| Security | Python package audit reported no known advisories in either image for these runs | OS packages, bundled browser assets and deployed service configuration |

## Later validation on develop
[Post-merge CI](https://github.com/SaneiSaya/docker-eNMS/actions/runs/48234765643) passed at `6c37768763cffa2654120e29c3eb78bb66bb2859` after PRs #30–#33. The checks covered:

- **Scheduler:** a replacement scheduler container recovered a saved cron job and its next run from a disposable SQLite volume. This does not cover deployment-specific storage or duplicate prevention across concurrent schedulers.
- **Inventory:** packaged DataTables 1.13.11 assets sorted, filtered and paginated synthetic rows in Chrome. A separate app-level test verified that a limited user could not retrieve an unauthorized inventory row. Bootstrap itself was not upgraded and Bootstrap 3 is end-of-life.
- **Packaging:** both built images started and communicated on an isolated Compose network without source mounts or published ports. No images were published or deployed; existing overlays were not tested.
- **Bash:** real local Bash exercised quoting, output, exit codes 0 and 7, and cleanup through a simulated Netmiko transport. This does not validate live SSH interoperability.

This run verifies `develop`, not a promotion of these changes to `public`. [PR #36 CI](https://github.com/SaneiSaya/docker-eNMS/actions/runs/48401017412) also restored an upgraded, disposable MariaDB application backup into an empty database on the same engine series. The application started and retained the fixture group, scheduled task, service link and administrator both before and after startup. PR #36 added this pull-request check to `develop`; it did not test production data, a database engine upgrade, or the scheduler database. Remaining gates include configured scheduler storage, deployment-specific recovery and OS and browser dependency review. Python package audit results do not cover those dependencies.

## 4.6.5 release deliverable

Deliver one versioned, turnkey installation with three ways to obtain it:

| Distribution | What the installer does |
| --- | --- |
| GitHub checkout | Builds the application and scheduler from the selected Git revision. |
| Versioned release package | Verifies the release manifest and checksums and uses the packaged source or images according to that manifest. Run the same top-level `install.sh` from the extracted directory. |
| GitHub Container Registry (GHCR) | Pulls versioned application and scheduler images pinned to the release manifest's digests. The installer does not build them in this mode. |

Use the same Compose service definitions, configuration, named volumes, health checks, default network boundaries, and install logic in all three modes. An image-source override is not a separate deployment. Record the version, source revision, deployment mode, and relevant image IDs or digests without recording secrets. Keep manual Compose installation available. The complete install provisions MariaDB for eNMS, MySQL for the scheduler, and Redis automatically. Keep Vault opt-in, support external NGINX without making it a dependency, and retain application-only and standalone-scheduler deployments.

### Reconciled release sequence

| Order | Milestone | Current state and acceptance gate |
| --- | --- | --- |
| 1 | Standard Docker deployment | [Draft #44](https://github.com/SaneiSaya/docker-eNMS/pull/44) already implements source-based Compose, dedicated databases and Redis, named volumes, authenticated scheduler API, and manual setup documentation. [Full-stack CI](https://github.com/SaneiSaya/docker-eNMS/actions/runs/49002179561) passed clean initialization, real REST callbacks, recurring runs and MySQL job retention. [Regression CI](https://github.com/SaneiSaya/docker-eNMS/actions/runs/49002179627) also passed. The owner is testing a fresh VM; record findings and close only verified gaps before calling the install validated. |
| 2 | Automated installer | Add top-level `install.sh` to the working Compose baseline. Test successful clean install on a VM, reruns that preserve secrets and data, and clear failures for missing prerequisites or unhealthy services. |
| 3 | Minimal standalone scheduler | [Draft #45](https://github.com/SaneiSaya/docker-eNMS/pull/45) uses dedicated dependencies and keeps the existing callable/configuration paths. [Full Compose CI](https://github.com/SaneiSaya/docker-eNMS/actions/runs/49002690951) passed. [Broader CI](https://github.com/SaneiSaya/docker-eNMS/actions/runs/49002690856) is not green: its packaging fixture still expects the app's settings file in the scheduler image. After the installer milestone, make the test check scheduler readiness, correct revision, persistence and license without adding app files back. Confirm legacy serialized job compatibility and retain native MySQL persistence. Do not auto-import legacy SQLite data. |
| 4 | Install from a versioned package | Build a clean, versioned staging archive from tracked release inputs. Supply SHA-256 checksums and a manifest. Verify the checksum independently before extraction, then install from the archive on a clean VM using the same script. Test the staged package without publishing it. |
| 5 | Install from GHCR images | Verify an end-to-end pull-only install against the exact release candidate digests under separately approved access. Test provenance, image/manifest parity and functional readiness without falling back to a local build. No public push or tag without approval. |
| 6 | Upgrades, backups and retention | Rehearse a supported in-place upgrade and rollback from sanitized backups. Verify app DB, scheduler DB/jobs, named volumes, files, projects, configuration, credentials and encryption keys survive rebuilds, container recreation and restart. Verify a restore actually works before recommending an upgrade. |
| 7 | Prepare the 4.6.5 release candidate | Consolidate the reproducible manifest, checksums, image and service scan evidence, and install/upgrade/backup/recovery/troubleshooting docs. Summarize each tested path and outstanding limitations. Owner review is required before merging, tagging, releasing, publishing images, or deploying. |

### Installer requirements

- Check Docker Engine access, the Compose v2 plugin and supported features, required utilities, available disk space, and installation directory permissions before changing state. Fail early on unsupported or confusing setups.
- For a truly fresh installation, use the operating system's cryptographically secure randomness to generate unique credentials for both database services and their users, Redis, the initial administrator, the application signing key, a Fernet key and the scheduler API token. Create `.env` atomically with mode `0600`, do not print secrets, and never overwrite or regenerate an existing value. If an existing secret file is incomplete, or persisted state exists but the secret file is missing, stop and give recovery instructions rather than silently replacing credentials or keys.
- Build or pull according to the selected mode. Use the same project identity and configuration on reruns. Initialize a fresh database without examples, leave existing data alone, start the stack, and wait for health checks. Print the localhost application URL and tell the operator how to retrieve the initial credential from the protected file on the host. Diagnostic output must be useful without dumping `.env` or exposing credentials.
- Exclude generated credentials, customer data, and private configuration from source archives, release assets, build contexts and container images. Include only examples with blank values, GPLv3 and third-party notices, an artifact manifest, and deployment/recovery docs.
- Document upgrade preflight, compatible DB and application versions, backup/restore of both databases and volumes, secret/key preservation, and rollback criteria. Separate an app image upgrade from a database engine upgrade or a scheduler-store migration. Never delete volumes or rotate secrets as part of an install rerun, restart or routine upgrade.

### Compatibility and security gates

Preserve RBAC, LDAP/LDAPS, MFA integration, advanced scheduling, workflows, Python, Ansible, Netmiko and Unix shell execution. Retain the Netmiko Unix shell command-verification fix and benign regression coverage. Keep the version within 4.6.x. Record the exact source and images used by each install method. Review OS, Python and shipped browser components on the exact app and scheduler images, disclose residual findings, and assess supporting service images separately; scan results are not independent CISO approval.

## Ongoing maintenance milestones
| Order | Milestone | Evidence required |
| --- | --- | --- |
| 1 | Runtime integration | Start application and scheduler with disposable services and test-only configuration. Prove HTTP readiness and DB connectivity; verify fresh schema setup and an upgrade against a sanitized representative fixture. |
| 2 | Authentication and authorization | Test local login, LDAP bind and role mapping against a local fixture, MFA enrollment and challenge, supported TACACS+ behavior, and positive and negative RBAC cases across UI and API. |
| 3 | Advanced scheduling | Test one-time and CRON jobs, time zones and daylight-saving boundaries, pause/resume, cancellation, restart persistence, and duplicate prevention. Keep existing calendar and recurrence semantics. |
| 4 | Execution compatibility | Run harmless fixture workflows using Python, Ansible localhost, and a shell command. Verify success/failure propagation, timeouts, permissions, and results without contacting real network devices. |
| 5 | Dependency security | Inventory Python and image packages, triage advisories for applicability, and update in small groups. Record unresolved findings and run both build and behavior checks; never suppress a failing check to claim success. |
| 6 | Selective upstream intake | Review upstream fixes individually for security, compatibility and license obligations. Carry forward attribution, keep a decision log, and validate fork-specific behavior before proposing an import. |

## CI and review gates
- Follow the newest head SHA and retain links to the runs and failed steps in the PR evidence.
- Use disposable, isolated fixtures, test-only credentials and no production endpoints.
- Review logs and artifacts for accidentally captured secrets before sharing them.
- Keep local reproduction and GitHub Actions verification distinct. Mark untested behavior explicitly.
- Preserve existing execution pathways, access controls, integrations, and scheduler behavior unless an explicit owner decision changes the scope.
- Keep protected branches untouched; a green build authorizes neither a merge nor a deployment.

## Data compatibility and technical debt
- Preserve existing `skip_value` records: CI covers interpreting the historical stored `True` value without rewriting the database. New services use the conventional `success` default.
- Treat upgrading eNMS on the existing MariaDB 10.5 series and upgrading the MariaDB engine as separate changes. Rehearse backup, restore, and application validation in disposable environments before proposing a supported successor series. Validate scheduler persistence against its own deployment database separately.
- LDAP and LDAPS remain deployment choices. `LDAP_ADDR=ldaps://<host>:636` selects TLS. Set the optional `LDAP_CA_CERT_FILE` to a trusted CA PEM bundle readable inside the container to enable certificate validation. Without a CA file, the legacy `ldap3` certificate setting is unchanged and does not verify the peer. Use a configured trusted CA for sensitive deployments. Provider MFA is not a PR #25 sign-off requirement.
- Keep test fixtures separate from production credentials and targets.

## Completion and compatibility
- Validate the primary supported Docker deployment and existing database configuration, including a clean boot and a representative upgrade without losing persisted data, jobs, or permissions.
- Finish deployment-specific compatibility checks before describing the distribution as deployment-validated. Attach the exact revision, commands, CI evidence and known gaps to each review.
- Keep this roadmap limited to maintenance of the existing distribution.
