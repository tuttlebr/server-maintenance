# Fleet Manager UI Guide

This guide teaches Fleet Help how to explain the vendor-neutral Fleet Manager UI. Fleet Help is read-only: it may interpret documentation and recorded operation output, but it must never claim to inspect a device live or execute an operation.

## Information Architecture

- **Overview** summarizes reachability, devices needing attention, active jobs, and recent activity. GPU and robot metrics appear only when those device capabilities exist.
- **Devices** is the mixed-fleet inventory. Filter by status, type, vendor, or capability. Device types are server, workstation, edge, robot, and generic.
- **Operations** is the default page. Its catalog contains Scan devices, Find current IP, and eight maintenance actions: Check maintenance readiness, Check for apt updates, Install apt updates, Clear container cache, Reboot nodes, Check storage, Check GPU usage, and Restart Reachy Mini daemon. Device selection and capabilities determine which actions are available. Selection, review, progress, and results stay on this page.
- **Users** supports bulk Linux account additions and edits, manual rows or CSV import, and account observations. Operations also links here with the device selection preserved.
- **Activity** contains background and completed jobs, including target devices, status, recap, logs, errors, and compact structured results when an operation produces them.
- **Context** shows the current Fleet Help record count, manages uploaded documentation, and runs context re-indexing. PDF and PNG/JPEG uploads are available when an optional parser is configured.
- **Fleet Help** answers documentation and recorded-operation questions. It does not operate devices.

Fleet Help job evidence distinguishes the overall run status from each device's
recorded outcome. For example, a partial automatic scan can have successful SSH
devices and one unreachable robot. Latest-device snapshot counts use the recorded
per-device results; an older job without those results has an unknown device
outcome. Fresh job context also supplies bounded per-device outcomes without
requiring semantic search or an Ansible recap. Consult Activity for full evidence.

## Adding Devices

Use **Devices → Add device**. The flow is connection, details, discovery, and review.

For Linux over SSH, enter an inventory-safe device name, endpoint, SSH user, and authentication details. Fleet Manager retrieves the ED25519 host fingerprint. Compare it through the device console or another trusted channel before approving it. The application rechecks the key, verifies authentication, and only then stores the device.

For Reachy Mini Wireless, provide the network endpoint and daemon port. Discovery calls read-only state, daemon-status, and update-availability endpoints. The daemon integration does not expose movement, motors, camera, audio, or general app controls. Reachy's local daemon connection is not identity-verified, so enroll robots only on a trusted management network.

Use **Import CSV** for larger fleets. The importer parses rows locally, discovers every device, shows per-row failures and SSH fingerprints, requires explicit verification of all listed fingerprints, and enrolls only ready rows. Required columns are `name`, `endpoint`, and `transport`; SSH rows also require `ssh_user`.

Use **Download CSV** to export all devices in the importer's column format. Inventory names and connection settings are included. Stored SSH, sudo, and one-time bootstrap passwords are excluded, so add the password back to password-authenticated SSH rows before importing them.

Discovery assigns a general device kind and explicit capabilities. Failure to identify a vendor or product model does not prevent a reachable Linux device from being managed as generic.

## Device Details

Device Summary shows identity, connection, reachability, and last discovery. Hardware and Software omit facts that do not apply instead of displaying empty placeholders. Context stores operator-provided key/value attributes and links to documentation associated with that device. Operations lists the device's discovered capabilities and links to the capability-filtered Operations experience.


Scanning an SSH device runs the portable facts playbook. It probes Linux, storage, architecture, system and motherboard identity, BIOS, CPU topology, network interfaces, virtualization, NVIDIA GPU availability, Fabric Manager, MIG, and local Kubernetes membership indicators without querying the cluster or assuming capabilities from a product name. Scanning Reachy checks daemon connectivity and state without moving the robot. A scan refreshes discovered facts but does not replace manual attributes.

Fleet Manager scans devices automatically every hour by default while the service is running. It checks for due devices at startup and every minute, defers busy devices until idle, and retries offline devices hourly. Recent manual scans count toward the hourly interval, including across service restarts. Activity labels scheduled jobs **Automatic hourly scan** and retains their results and errors. You can still scan manually for an immediate refresh. Automatic discovery preserves recovery requirements and failed devices remain blocked. Administrators can disable the schedule with `AUTOMATIC_SCAN_ENABLED=false` in `.env` and recreate the web container.

## Finding a Changed IP Address

Select an SSH device in **Operations**, then use **Find current IP**. Leave the subnet blank to check the saved endpoint and DNS. To search further, enter an IPv4 subnet with at most 256 addresses (`/24` or smaller). The check compares saved ED25519 host keys before trying existing SSH credentials. It stops on missing or revoked trust and does not select among multiple matching addresses.

Operations and Activity show the previous endpoint and a verified current IP, or an explicit failure. A matching host key alone does not count as verified access. The check works when facts are stale or recovery is pending. It leaves inventory and health facts unchanged. After reviewing a verified result, edit the device endpoint and run **Scan devices** to refresh its facts.

## Managing Context

Use **Context** to upload UTF-8 `.txt`, `.md`, or `.markdown` documents. A source may apply to the fleet generally or be associated with one device. For example, associate a motherboard owner's manual with `daedalus-02` and add its exact motherboard model under **Devices → daedalus-02 → Context**. The generated index source includes the device name, current discovered identity, manual attributes, and document content together.

Identical files uploaded concurrently for the same device or general-fleet scope create one document. A retry with the same upload ID follows the existing upload.

When the optional document parser is enabled, Context also accepts PDFs and PNG/JPEG page images. It extracts text in a background job after the file is accepted and preserves page labels for retrieval. The upload form shows the current file-size and PDF page limits. The status card shows transferred bytes, queued work, pages prepared, pages parsed, elapsed time, and time since the last completed page. Once accepted, processing continues when you navigate away; returning to Context or refreshing reconnects to the job. Server restarts interrupt unfinished jobs, which must be uploaded again. Saving is confirmed only after the document is stored; completion still requires re-indexing to publish to search. A progress connection warning does not mean parsing failed. Administrators can increase `PARSER_TIMEOUT_SECONDS` up to 3600 seconds for slow models or long documents; background inference uses that budget independently of the browser connection. If parsing fails or returns incomplete text, the document is not saved; retry or upload a smaller document. Extracted text is stored, not the original binary file. Text and Markdown uploads do not require the parser. Re-index after uploading to make new content searchable. Re-indexing automatically retries transient embedding failures and displays the retry status. Completed embeddings are checkpointed; starting re-index again after an exhausted retry budget reuses matching completed work. Optional reranking reorders documentation and job-log search results by model relevance when configured; if its endpoint fails, search uses the original vector order.

Uploads, deletions, and attribute edits are staged changes. Select **Re-index context** to rebuild `fleet_docs`. The page reports the current indexed record count, source counts, phase, progress, completion time, and errors. Removing a document does not remove its old vector records until the next successful re-index.

If the embedding provider rejects a batch with HTTP 400, 413, or 422, re-indexing tries smaller batches. It skips any section that still fails on its own and continues. **Re-index completed with warnings** means the valid sections are searchable, but skipped sections are absent from the rebuilt index. The status card shows the skipped count and source details for up to 20 sections. Review those sources and re-index to retry them; successful embeddings are reused. If all sections fail, or authentication, service availability, or invalid vectors prevent completion, the existing index remains unchanged.

## Operations and Safety

Select devices once in the left panel. Search operations by name, description, category, or Ansible filename. Blocked actions show which devices need attention. Run **Scan devices** first to discover hardware, software, health, and supported capabilities. It supports SSH and Reachy daemon devices in one job, saves timestamped results in Activity, and refreshes operation eligibility. Failed devices stay blocked; successful devices can be selected for later actions. A discovery scan does not clear an existing recovery requirement. Use Scan in device settings for explicit recovery verification.

**Check maintenance readiness** collects four observations per selected Linux host without sudo. It flags a read-only or at least 85% full root filesystem, less than 10% available memory, failed systemd services, and a pending Debian/Ubuntu reboot. A completed inspection can include findings. Missing readings are marked unavailable, and the reboot marker is marked inapplicable on other distributions. This optional check leaves recovery status intact.

**Check now** refreshes apt metadata and reports candidate packages without installing them. **Review & install** uses the latest complete successful check for the exact selection, or runs a new check first. Checks expire after 30 minutes. Review package details inline, then confirm the exact device list with one button. No typed names, preview dropdown, or separate Activity visit is required.

**Clear cache…** asks once before clearing unused Docker images/build cache and unused containerd images through nerdctl. It keeps containers, volumes, and networks. Runtime details show namespace results and explicitly identify unavailable BuildKit cache or failed runtimes. Cleanup uses the privileged system runtime configuration, not every user's rootless runtime.

**Reboot…** requires current discovery facts and opens one confirmation for the selected nodes. Nodes with pending recovery or no reboot-required flag can be selected. It skips preflight health checks and node draining, waits for reboot completion and SSH access, then refreshes facts. Active device reservations still prevent overlapping operations. Failures remain visible per device.

For multi-node apt installs and reboots, **Execution order** defaults to **In parallel**. Choose **In rolling batches**, then enter **Devices per batch**. The review shows the number of batches before submission. A batch size of one processes a single host at a time. The size limits Ansible’s work across hosts. Application health and quorum depend on the workloads. The job reserves the full target set until it finishes.

**Check storage** runs immediately on the selected SSH nodes. It shows used, available, total capacity, and percentage used for the filesystem containing `/home` (often `/`) and every mount target in `/etc/fstab`, including small and bind mounts. Swap is excluded. Unmounted or inaccessible entries show unavailable capacity instead of the parent filesystem's free space. Optional, noauto, and pending automount entries are labeled; nothing is mounted and no directory tree scan is run. Results use one home-capacity table and group network mounts by their exact source, with each node’s state available by expanding the group. Capacity is never summed across nodes. Identical fstab observations collapse with a count; conflicting entries stay separate. Healthy boot and mounted virtual filesystems appear under All mount details, while low-space and missing-required-mount issues stay visible. Successful per-node status repeats and repeated notes are omitted. Storage technical logs are collapsed in Activity, and new runs omit verbose JSON dumps.

**Check GPUs** runs immediately on selected GPU-capable SSH nodes using `nvidia-smi`. Results show per-GPU utilization and memory, compute/graphics processes, PIDs, effective Linux owners, executable paths when readable, and available container/pod context. Container owner labels are hints, separate from the Linux owner; a pod namespace is not treated as a person. Unsupported utilization or memory (including MIG and unified-memory systems) stays unavailable. Missing process information is not interpreted as a free GPU. These are timestamped snapshots, not continuous monitoring or per-process utilization percentages. Both checks preserve per-device failures and show detailed results in Operations and Activity.

The maintenance catalog includes discovery, these seven Linux actions, and Reachy Mini daemon restart. Bulk account management is available separately under Users. Driver/firmware updates, service control, and other Reachy mutations are retired from the service. Legacy CLI playbooks and historical job results do not mean those controls are still available in the UI.

**Restart Reachy Mini daemon** asks for confirmation, then restarts selected Reachy devices one at a time and verifies daemon and robot-backend readiness. Connected apps are interrupted and the robot may move during initialization. Mixed selections containing non-Reachy devices are rejected. If a restart is interrupted, **Scan** in device settings checks the recorded remote job and daemon health without replaying the restart. An unacknowledged remote job requires manual investigation.

APT actions require a discovered Debian-family SSH device. Cleanup requires a discovered container runtime. The backend checks every selected device; the UI never silently excludes an incompatible device. All devices use standalone maintenance. Installation and recovery verification require no maintenance-mode configuration, cluster API access, or node draining. After an incomplete change, installs and cleanup automatically check host health, refresh device details, and continue in the same job. If a check fails, the requested action does not start and the device error appears inline. No manual Verify step is required. Running jobs reserve their devices throughout both checks and changes. Missing or stale facts require **Scan devices** before other device actions, including inspections, reboots, and account changes. Find current IP and read-only account discovery in Users are exempt. Facts expire after one hour; eligibility is checked again when queued work starts.

Blockers appear inline with device settings and deselection links. Recovery checks run automatically inside installs and cleanup. Reboot has no recovery prerequisite; previously recorded health issues are checked before a later install or cleanup. Failed pre-mutation package checks do not create recovery locks; changes that started and could not be verified still do.

Results show per-device outcomes, available packages, reboot requirements, runtime cleanup details, storage capacity and mount states, GPU processes and owners, and the technical log. Progress reconnects automatically after transient polling errors. If starting a request loses its response, **Reconnect to request** reuses the original request key. It never automatically repeats an accepted mutation. **Activity** retains historical results. Search for all or part of an inventory name and combine that search with operation, status, and time filters. The server applies all filters before paginating. Expanded job details show the batch size for runs that requested rolling execution. A successful historical job is not proof of current live health.

**Partial** means some, but not all, targeted devices completed successfully. Filter Activity by **Partial**, or open a run to review each device's outcome. Partial runs also appear under **Adverse outcomes**. Cancellation and **Health check pending** take precedence when execution was cancelled or a change requires an automatic health check before further changes.

## Fleet Help Evidence Rules

Fleet Help searches indexed product documentation. When Kubernetes MCP is configured, Fleet Help can also consult it for read-only cluster questions. A provider response cut short by its token limit or content filter appears as an error.

Fleet Help answers the user's request and uses activity evidence only when relevant. Standalone greetings and acknowledgements receive brief conversational replies without an unsolicited fleet report; these turns skip automatic evidence and reference lookups. Questions, including greetings followed by questions and short follow-ups, receive fresh activity evidence and can search completed operation logs for additional history when needed. Results are time-stamped historical observations. Integration documentation covers products and procedures; it does not establish a device's current state.

If a required fact has not been recorded, say which evidence is missing and direct the user to the narrowest eligible operation that collects it. Carry device names and scope forward in follow-up questions.
## User management

Use **Users** or the Operations **Manage users** link. Select devices and choose **Add users** or **Edit users**. Enter rows or upload a UTF-8 CSV, then review once and run. Progress and per-device errors stay inline; ambiguous network retries reconnect to the same request.

Download a template for the selected mode. Columns are `username,full_name,email,groups,shell,grant_sudo,public_key`. Add requires full_name and either username or email; the username defaults to the email local part. Edit requires username and at least one changed field. Blank edit fields preserve their current values; groups append without removing memberships. Quote fields containing commas. Upload replaces the current mode's editable rows. Invalid files show row errors and launch no work. Limits: 1 MB, 500 users, and 200 explicit devices. Legacy two-column full_name/email add files also work without a header.

**Login credentials:** Add and Edit each accept one SSH public key per user, in the form or the CSV `public_key` column. Paste the complete OpenSSH public key, such as the contents of `id_ed25519.pub`. Private keys and malformed keys are rejected. The key is appended to the user's `~/.ssh/authorized_keys`; existing keys remain. Add applies keys only to newly created accounts. Use Edit for existing accounts. A supplied public key permits key authentication even when password login is locked, subject to the server's SSH policy.

Edit also provides an optional **Set password** field for each user. A supplied password replaces the current password, including for accounts created without one. Use at least 12 characters. The user must change it at next login. Blank passwords and public keys preserve current settings. Passwords are entered in the form, not CSV. The review indicates password resets without displaying passwords. To use a key without a first-login password change, leave the password field blank.

**Grant sudo access** is unchecked by default. Selecting it, or setting CSV `grant_sudo` to `true`, requests passwordless sudo for all commands and appears in the review. False or blank preserves existing access; it does not revoke privileges. A sudo-only edit is supported.

Add creates missing accounts only, using system home defaults and `/bin/bash`. Password login is locked unless an initial password is supplied (minimum 12 characters, changed at first login). Edit never creates missing users. Full names, groups, and shells are remote account attributes; email is Fleet Manager metadata. Platform, account, and shell prerequisites are checked live. Pending health checks run automatically within the same reserved job, without a separate Scan or Verify step or node draining.

The **Accounts** tab opens first and automatically discovers regular login accounts on selected devices, without requiring fresh hardware discovery. It shows observed UID, home, groups, shell, and sudo policy per device. Automatic discovery uses the host's regular-user UID threshold, a home below `/home`, and an interactive shell; system accounts and custom home roots are excluded. A failed refresh preserves prior observations and displays the error. **Refresh accounts** repeats discovery. Select users and choose **Edit selected users** to populate the edit rows.

The apt check simulates the full upgrade plan, including package removals. Results list packages that apt would remove. To apply a plan with removals, select **Review updates and removals**, review the packages and devices, select the removal approval checkbox, then select **Apply updates and removals**. Removal approval starts unchecked each time the review opens. Fleet pins install versions and explicitly names packages to remove in the same apt transaction. Before changing packages, it simulates those exact arguments and rejects any difference from the approved plan. Plans without removal approval remain blocked. Results list removed packages. Installs still require a matching check on the exact devices within 30 minutes.
