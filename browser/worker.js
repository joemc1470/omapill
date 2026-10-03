// Only download metadata reaches the local Unix bridge. No URLs or browsing data.
const samples = new Map();
let port;
let timer;
let ticking = false;
function connect() {
  if (port) return port;
  port = chrome.runtime.connectNative('io.omapill.downloads');
  port.onDisconnect.addListener(() => { void chrome.runtime.lastError; port = null; });
  return port;
}
async function publish(item) {
  const now = Date.now();
  const previous = samples.get(item.id);
  const speed = previous && now > previous.time
    ? Math.max(0, (item.bytesReceived - previous.bytes) * 1000 / (now - previous.time)) : null;
  samples.set(item.id, {time: now, bytes: item.bytesReceived});
  try {
    connect().postMessage({id: 'chromium:' + item.id, name: item.filename.split('/').pop(),
      path: item.state === 'complete' ? item.filename : '', received: item.bytesReceived,
      total: item.totalBytes, state: item.state, speed});
  } catch (_) { port = null; }
  if (item.state !== 'in_progress') samples.delete(item.id);
}
async function tick() {
  if (ticking) return;
  ticking = true;
  clearTimeout(timer);
  try {
    const items = await chrome.downloads.search({state: 'in_progress'});
    await Promise.all(items.map(publish));
    if (items.length) timer = setTimeout(tick, 1000);
  } finally { ticking = false; }
}
chrome.downloads.onCreated.addListener(item => { publish(item); tick(); });
chrome.downloads.onChanged.addListener(async change => {
  const [item] = await chrome.downloads.search({id: change.id});
  if (item) publish(item);
});
chrome.alarms.create('downloads', {periodInMinutes: 0.5});
chrome.alarms.onAlarm.addListener(tick);
tick();
