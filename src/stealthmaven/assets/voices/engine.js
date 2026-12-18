// Speech engine for the voices in manifest.json. Google Chrome speaks them with a
// network service; this one reports the utterance as spoken, over roughly the time
// speaking it would take, without producing sound.
let timer = null;

chrome.ttsEngine.onSpeak.addListener((text, options, sendEvent) => {
  clearTimeout(timer);
  sendEvent({type: 'start', charIndex: 0});
  const rate = options.rate || 1;
  const ms = Math.max(300, (text.length * 60) / rate);
  timer = setTimeout(() => sendEvent({type: 'end', charIndex: text.length}), ms);
});

chrome.ttsEngine.onStop.addListener(() => {
  clearTimeout(timer);
});
