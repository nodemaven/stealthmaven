// Speech engine for the voices in manifest.json. Google Chrome speaks them with a
// network service; this one reports the utterance as spoken, over roughly the time
// speaking it would take, without producing sound.
//
// The wait is split into steps of at most 20 s, each ending in an extension API
// call: a service worker that makes no such call for 30 s is stopped, and its
// timers with it, so a single long timer could stop before the end is reported.
const STEP_MS = 20000;
let timer = null;
let utterance = 0;

function waitThenEnd(id, remaining, done) {
  timer = setTimeout(() => {
    if (id !== utterance) return;
    if (remaining <= STEP_MS) return done();
    chrome.runtime.getPlatformInfo(() => waitThenEnd(id, remaining - STEP_MS, done));
  }, Math.min(remaining, STEP_MS));
}

chrome.ttsEngine.onSpeak.addListener((text, options, sendEvent) => {
  clearTimeout(timer);
  const id = ++utterance;
  sendEvent({type: 'start', charIndex: 0});
  const rate = options.rate || 1;
  const ms = Math.max(300, (text.length * 60) / rate);
  waitThenEnd(id, ms, () => sendEvent({type: 'end', charIndex: text.length}));
});

chrome.ttsEngine.onStop.addListener(() => {
  clearTimeout(timer);
  utterance++;
});
