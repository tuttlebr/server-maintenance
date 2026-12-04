export const SCAN = 'system.scan';
export const READINESS = 'system.assess';
export const IP_CHECK = 'system.ip.check';
export const CHECK = 'system.packages.preview';
export const INSTALL = 'system.update';
export const CLEANUP = 'containers.cleanup';
export const REBOOT = 'system.reboot';
export const STORAGE = 'storage.inspect';
export const GPU = 'gpu.inspect';
export const REACHY_RESTART = 'reachy.daemon.restart';
export const ACTION_IDS = [SCAN, IP_CHECK, READINESS, CHECK, INSTALL, CLEANUP, REBOOT, STORAGE, GPU, REACHY_RESTART];
export const PLAYBOOKS = {[SCAN]:'host_facts.yml',[READINESS]:'host_readiness.yml',[IP_CHECK]:'host_ip_check.yml',[CHECK]:'package_preview.yml',[INSTALL]:'system_update.yml',[CLEANUP]:'docker_cleanup.yml',[REBOOT]:'reboot.yml',[STORAGE]:'storage_analysis.yml',[GPU]:'gpu_usage.yml',[REACHY_RESTART]:REACHY_RESTART};
export const ACTIVE = ['pending', 'running', 'cancelling'];
export const namesFor = (job) => String(job?.target_devices || '').split(',').filter(Boolean);
export function needsScan(device, now = Date.now()) {
  const raw = device.discovered_at;
  const observed = Date.parse(raw && !/(Z|[+-]\d\d:\d\d)$/.test(raw) ? `${raw}Z` : raw);
  return !!device.facts_stale || !Number.isFinite(observed) || now - observed > 60 * 60_000;
}
export function sameTargets(job, devices) {
  const names = namesFor(job);
  return devices.length > 0 && names.length === devices.length && devices.every(d => names.includes(d.inventory_name));
}
export function packageRemovals(report) {
  return [...new Set([...(report.removals || []), ...(report.changes || []).filter(line => line.startsWith('Remv ')).map(line => line.split(' ')[1])])];
}
export function requiresPackageRemoval(job) {
  return (job?.result_artifacts || []).some(r => r.report_type === 'packages' && (r.removal_count > 0 || packageRemovals(r).length > 0));
}
export function validPackageCheck(job, devices, now = Date.now()) {
  if (requiresPackageRemoval(job)) return false;
  if (job?.playbook !== 'package_preview.yml' || job.status !== 'success' || !sameTargets(job, devices)) return false;
  const raw = job.finished_at;
  const finished = Date.parse(raw && !/(Z|[+-]\d\d:\d\d)$/.test(raw) ? `${raw}Z` : raw);
  if (!Number.isFinite(finished) || now - finished >= 30 * 60_000 || finished > now + 60_000) return false;
  const reports = job.result_artifacts?.filter(r => r.report_type === 'packages') || [];
  return devices.every(d => reports.some(r => r.hostname === d.inventory_name && /^[a-f0-9]{64}$/.test(r.fingerprint)));
}
export function blockers(operation, selectedIds, devices, staleIds = new Set()) {
  const eligible = new Set(operation?.eligible_device_ids);
  const excluded = new Map((operation?.excluded_devices || []).map(device => [device.id, device.reason]));
  const byId = new Map(devices.map(device => [device.id, device]));
  return selectedIds.flatMap(id => {
    const device = byId.get(id);
    if (!device) return [{id, name: `Device #${id}`, reason: 'This device is no longer available.'}];
    if (!eligible.has(id)) return [{id, name: device.name, reason: excluded.get(id) || 'Not available for this action.'}];
    if (staleIds.has(id) && ![SCAN, IP_CHECK].includes(operation.id)) {
      return [{id, name: device.name, reason:'Scan devices first. Device facts are missing or stale.'}];
    }
    return [];
  });
}
export function packageCount(job) {
  return (job?.result_artifacts || []).filter(r => r.report_type === 'packages').reduce((sum, r) => sum + (r.package_count ?? (r.changes || []).filter(line => line.startsWith('Inst ')).length), 0);
}
export const statusLabel = (status) => ({pending:'Queued', running:'Running', cancelling:'Stopping', success:'Completed', partial:'Partially completed', failed:'Failed', recovery_required:'Health check pending', unreachable:'Unreachable', not_checked:'Not reached', verification_failed:'Health check failed', cancelled:'Cancelled', not_started:'Not started'})[status] || status;

export const updateLabel = (count) => `${count} ${count === 1 ? "update" : "updates"}`;
export function packageRows(report) {
  return (Array.isArray(report.changes) ? report.changes : []).filter(line => line.startsWith('Inst ')).map(line => {
    const match = /^Inst (\S+)(?: \[([^\]]+)\])? \((\S+)/.exec(line);
    return match ? {name:match[1], current:match[2] || '', available:match[3]} : {name:line.slice(5),current:'',available:'See technical log'};
  });
}
