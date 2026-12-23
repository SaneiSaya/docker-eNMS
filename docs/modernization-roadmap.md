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

## 4.6.5 release candidate

The published tag and the candidate on `develop` have different contents. Record the tested commit and image IDs with every deployment. The candidate includes the minimal scheduler (#45), transactional changelog writes (#51), guided migration (#53), and matching source and container assets for jQuery 3.6.4 and Bootstrap Select 1.13.18. The scheduler uses its own JSON configuration and dedicated dependencies. The application retains its existing Ansible, Netmiko, workflow, reporting and authentication features.

### Installation and distribution

| Path | Current coverage | Remaining acceptance work |
| --- | --- | --- |
| Source checkout | [Compose deployment](docker-deployment.md) and `./install.sh` build both images. MariaDB is the default for eNMS, SQLite is optional, and the scheduler uses MySQL. Redis is part of the stack. Demo data requires `--demo`. | Verify a fresh VM installation, an idempotent rerun and recovery after a failed upgrade. Record the exact revision and image IDs. |
| Versioned package | CI rehearses saving, loading and running both images. The published source release has no separate installer bundle. | Stage a clean archive with a manifest, independent SHA-256 verification, license notices and recovery instructions. Test installation from the extracted archive on a clean VM before publishing. |
| GHCR | Planned. The source installer builds locally. | Publish approved images with provenance, pin both digests in the manifest and verify a pull-only install without a fallback build. |

Keep the same Compose services, network boundaries, health checks and persistent volumes across delivery methods. Preserve manual Compose, optional external NGINX and Vault, application-only installs and the standalone scheduler. Keep secrets and runtime files out of build contexts, release archives and manifests.

### Upgrade and recovery gates

- Verify prerequisites, free space and protected configuration. On rerun, preserve the project identity, database credentials, Redis and scheduler secrets, signing and encryption keys. Stop for incomplete configuration or missing keys on populated volumes.
- Back up and test restoring the application database, scheduler jobs, files, projects, volumes and protected configuration. Separate an application upgrade from a database engine upgrade or scheduler store conversion. Never import legacy scheduler data automatically.
- On Smokeping, verify manual and scheduled Linux health checks, persisted jobs, report links through NGINX, Files Manager and workflow selection. Test audit rollback and portable versus full migration using disposable data. Confirm that private values stay excluded in portable mode.
- Verify searchable device selection, credential selection and migration options in Chrome. Keep the bundled picker JS and CSS paired. Test the source and image against the same jQuery file.
- Record scan findings for the application, scheduler and supporting images, unresolved compatibility gaps, rollback criteria and owner acceptance before promotion. Preserve the original release revision for recovery.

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
