# docker-eNMS modernization roadmap

## Scope
Maintain an independent, secure network automation platform while preserving the existing GPLv3 code, notices, attribution, and functional behavior. Prefer small, reversible changes and draft PRs. Do not merge into `develop` or `public`, release, remove functionality, or deploy without explicit owner approval.

## Baseline: Python 3.12
[Draft PR #25](https://github.com/SaneiSaya/docker-eNMS/pull/25), branch `modernization/python312`. The [verified CI run](https://github.com/SaneiSaya/docker-eNMS/actions/runs/47754022007) validated Compose configuration, built the application and scheduler images, checked Python 3.12 and installed dependencies, and ran import and command smoke checks. That is not evidence that the full application, database, authentication, or scheduler works under realistic conditions.

## Milestones
| Order | Milestone | Evidence required |
| --- | --- | --- |
| 1 | Runtime integration | Start application and scheduler with disposable services and test-only configuration. Prove HTTP readiness and DB connectivity; verify fresh schema setup and an upgrade against a sanitized representative fixture. |
| 2 | Authentication and authorization | Test local login, LDAP bind and role mapping against a local fixture, MFA enrollment and challenge, and positive and negative RBAC cases across UI and API. |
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
