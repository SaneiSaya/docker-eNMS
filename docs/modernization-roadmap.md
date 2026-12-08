# docker-eNMS modernization roadmap

## Scope
Maintain docker-eNMS as a stable, secure, backward-compatible distribution of eNMS. Preserve existing functionality, supported deployment configuration and database behavior, GPLv3 notices, copyrights, and source attribution. Track inherited and third-party licenses. Prefer small, reversible changes and draft PRs. No rebranding, major redesign, or experimental features in this repository. Do not merge into `develop` or `public`, release, remove functionality, or deploy without explicit owner approval.

## Baseline: Python 3.12
[Draft PR #25](https://github.com/SaneiSaya/docker-eNMS/pull/25), branch `modernization/python312`. [CI run #34](https://github.com/SaneiSaya/docker-eNMS/actions/runs/47904353589) verified the following against commit `523c30c`. This is fixture evidence, not a deployment or a completed modernization.

| Area | Verified in CI | Not yet verified |
| --- | --- | --- |
| Runtime and data | Compose syntax, both Python 3.12 images, installed-package consistency, clean SQLite and MariaDB 10.5 startup, and selected legacy MariaDB records retained by the new application | Full schema and customer-specific data; managed deployment overlays; database-engine upgrade and backup/restore |
| Authentication and access | Local login, rejection, logout, limited-group access, and an existing low-privilege LDAP user with a mock directory | Deployment-specific MFA, live LDAP/TACACS+ integration, broader API and object-level role coverage |
| Scheduling | Cron next-run calculation, recurring callbacks, pause, resume, and delete against a loopback receiver | Persistence across scheduler restart, supported deployment database, one-time jobs, time zones and DST |
| Execution | Persisted Python-to-Ansible-on-localhost workflow, including a legacy skip setting, and a separate mocked shell adapter test | Full shell workflow, failure branches, timeout, cancellation and permissions matrix |
| Security | No dependency vulnerabilities are ruled out by build or package-consistency checks | Inventory and audit both built images, including Python, OS and browser assets; map findings to compatibility-tested changes |


## Milestones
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
- Finish the authentication, scheduling and execution checks above before declaring the baseline validated. Attach commands, exact revision and CI evidence to the draft review; record known gaps, technical debt and compatibility decisions.
- Keep this roadmap limited to maintenance of the existing distribution.
