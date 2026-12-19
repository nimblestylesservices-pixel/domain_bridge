const $ = (selector) => document.querySelector(selector);
const sessionKey = 'domainbridge-session';
let state = null;
let busy = false;
let toastTimer;
let recorder = null, recordingStream = null, recordingToken = 0;
const micButton = $('#mic-button');

function stopSpeech() {
  if ('speechSynthesis' in window) window.speechSynthesis.cancel();
}
function cancelRecording() {
  recordingToken += 1;
  if (recorder?.state === 'recording') recorder.stop();
}
function escapeText(value) {
  return String(value ?? '').replace(/[&<>"']/g, (char) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
}
function safeUrl(value) {
  try { const url = new URL(value, window.location.origin); return ['http:', 'https:'].includes(url.protocol) ? url.href : ''; }
  catch { return ''; }
}
function toast(message) {
  const el = $('#toast'); el.textContent = message; el.classList.add('show');
  clearTimeout(toastTimer); toastTimer = setTimeout(() => el.classList.remove('show'), 4500);
}
async function readApiResponse(response) {
  const body = await response.text();
  let data = null;
  try { data = body ? JSON.parse(body) : null; } catch { /* Handle plain-text proxy/server errors below. */ }
  if (!response.ok) {
    if (data?.detail) throw new Error(data.detail);
    if (response.status >= 500) throw new Error('The app server hit an internal error. Check the terminal running DomainBridge for its traceback.');
    throw new Error(body.slice(0, 240) || `Request failed (${response.status}).`);
  }
  if (!data || typeof data !== 'object') throw new Error('The app server returned an unreadable reply. Refresh the page and try again.');
  return data;
}
function getSavedSession() {
  try { return localStorage.getItem(sessionKey); }
  catch { return null; } // Private browsing / strict storage settings must not block chat.
}
function saveSession(id) {
  try { localStorage.setItem(sessionKey, id); }
  catch { /* Session still works until this tab is closed. */ }
}
function appendMessage(text, type='assistant') {
  if (!text) return;
  const row = document.createElement('div'); row.className = `message ${type}`;
  // Community invites and learning resources in engine replies should be clickable.
  // Build anchors with DOM APIs rather than injecting model or user text as HTML.
  const urls = /https?:\/\/[^\s<>"']+/g;
  let cursor = 0, match;
  while ((match = urls.exec(text)) !== null) {
    let raw = match[0], trailing = '';
    while (/[),.!?;:]$/.test(raw)) { trailing = raw.slice(-1) + trailing; raw = raw.slice(0, -1); }
    row.append(document.createTextNode(text.slice(cursor, match.index)));
    const href = safeUrl(raw);
    if (href) {
      const link = document.createElement('a'); link.href = href; link.textContent = raw;
      link.target = '_blank'; link.rel = 'noopener noreferrer'; row.append(link);
    } else row.append(document.createTextNode(raw));
    if (trailing) row.append(document.createTextNode(trailing));
    cursor = match.index + match[0].length;
  }
  row.append(document.createTextNode(text.slice(cursor)));
  $('#messages').appendChild(row); $('#messages').scrollTop = $('#messages').scrollHeight;
}
const QUICK_ACTIONS = [
  ['plan', 'Show my plan'], ['plan:download', 'Download my plan'], ['progress', 'My progress'], ['sched:start', 'Add to my calendar'],
  ['more', 'More ways to learn'], ['community', 'Community'], ['checkin', 'Weekly check-in'], ['fix', 'Correct something'],
];
function renderQuickActions(hasGoal) {
  const box = $('#quick-actions'); box.replaceChildren();
  box.classList.toggle('hidden', !hasGoal);
  QUICK_ACTIONS.forEach(([id, label]) => {
    const button = document.createElement('button'); button.type = 'button'; button.className = 'quick-action';
    button.textContent = label;
    button.addEventListener('click', () => {
      if (id === 'plan' || id === 'progress') setJourneyOpen(true);
      perform('/api/choice', {choice_id:id}, {userText:label});
    });
    box.appendChild(button);
  });
}
function renderAttachments(items) {
  const box = $('#attachments'); box.replaceChildren();
  (items || []).forEach((item) => {
    const link = document.createElement('a'); link.className = 'attachment-link';
    link.href = `data:${item.mime};base64,${item.data}`; link.download = item.filename;
    link.textContent = `↓ Download ${item.filename}`; box.appendChild(link);
  });
}
function renderChoices(choices) {
  const box = $('#choices'); box.replaceChildren();
  (choices || []).forEach((choice) => {
    const button = document.createElement('button'); button.type = 'button'; button.className = 'choice-button';
    button.textContent = choice.label;
    button.addEventListener('click', () => {
      if (choice.id === 'progress:test') setJourneyOpen(true);
      perform('/api/choice', {choice_id: choice.id}, {userText: choice.label});
    });
    box.appendChild(button);
  });
}
function renderProgress(progress, tracking, hasGoal) {
  const percent = Math.max(0, Math.min(100, Number(progress?.percent || 0)));
  $('#progress-percent').textContent = `${percent}%`;
  const track = $('#overall-progress-track'); track.setAttribute('aria-valuenow', String(percent));
  $('#overall-progress-fill').style.width = `${percent}%`;
  $('#progress-hours').textContent = progress ? `${progress.hours_credited} / ${progress.hours_needed}` : '0 / 0';
  $('#progress-week').textContent = progress ? `${progress.week_minutes} / ${progress.week_target}` : '0 / 0';
  $('#progress-streak').textContent = `${progress?.streak || 0} day${progress?.streak === 1 ? '' : 's'}`;
  const hint = $('#progress-hint');
  if (!hasGoal) hint.textContent = 'Choose a direction and build your plan to start tracking.';
  else if (!tracking) hint.textContent = 'Your plan is ready. Sign in with a nickname and PIN to save activity and see your progress here.';
  else if (progress) hint.textContent = `${progress.status}${progress.next_step ? ` · Next up: ${progress.next_step}` : ' · All planned steps are complete'}.`;
  else hint.textContent = 'Progress data will appear as you log study time and complete steps.';
  const steps = $('#progress-steps'); steps.replaceChildren();
  (progress?.steps || []).forEach((item) => {
    const row = document.createElement('div'); row.className = 'progress-step';
    const head = document.createElement('div'); head.className = 'progress-step-head';
    const title = document.createElement('strong'); title.textContent = item.skill_name;
    const badge = document.createElement('span'); badge.textContent = item.level_label;
    head.append(title, badge);
    const bar = document.createElement('div'); bar.className = 'progress-track step-progress-track';
    const fill = document.createElement('span'); fill.style.width = `${Math.max(0, Math.min(100, Number(item.percent || 0)))}%`; bar.appendChild(fill);
    const status = document.createElement('small'); status.textContent = `${item.status} · ${item.percent}%`;
    row.append(head, bar, status); steps.appendChild(row);
  });
  $('#skill-check-button').disabled = !hasGoal;
}
function renderPathway(pathway) {
  const empty = $('#pathway-empty'), content = $('#pathway-content'), status = $('#plan-status');
  content.replaceChildren();
  if (!pathway) { empty.classList.remove('hidden'); content.classList.add('hidden'); status.textContent = 'WAITING FOR YOU'; status.classList.remove('ready'); return; }
  empty.classList.add('hidden'); content.classList.remove('hidden'); status.textContent = pathway.feasible ? 'YOUR PLAN IS READY' : 'PLAN NEEDS A TWEAK'; status.classList.add('ready');
  const summary = document.createElement('section'); summary.className = 'summary-card';
  const duration = Number(pathway.weeks_needed || 0);
  const rhythm = pathway.session_plan || {};
  const cadence = rhythm.style === 'daily micro-sessions' ? `About ${rhythm.minutes_per_day} minutes a day, ${rhythm.days_per_week} days a week.` : `${rhythm.sessions_per_week || 'A few'} sessions a week of about ${rhythm.session_minutes || 45} minutes.`;
  summary.innerHTML = `<h3 class="summary-title">${escapeText(pathway.role_name)}</h3><div class="summary-sub">${pathway.feasible ? 'This pathway fits' : 'This pathway currently needs'} your timeframe · ${duration} weeks estimated</div><div class="metrics"><div class="metric"><strong>${escapeText(Math.round(pathway.core_hours || 0))}</strong><span>Core hours</span></div><div class="metric"><strong>${escapeText(Math.round((pathway.confidence || 0)*100))}%</strong><span>Confidence</span></div><div class="metric"><strong>${escapeText(pathway.risk_level)}/3</strong><span>Risk level</span></div></div><p class="rhythm">✦ &nbsp;${escapeText(cadence)}</p>`;
  content.appendChild(summary);
  if (pathway.advisory) { const note = document.createElement('div'); note.className = 'advisory'; note.textContent = pathway.advisory; content.appendChild(note); }
  (pathway.steps || []).forEach((step, i) => {
    const card = document.createElement('article'); card.className = 'step-card';
    const head = document.createElement('div'); head.className = 'step-head';
    head.innerHTML = `<span class="step-index">${String(i+1).padStart(2,'0')}</span><div><h3>${escapeText(step.skill_name)}${step.beyond_timeframe ? ' · Later' : ''}</h3><small>Weeks ${escapeText(step.start_week)}–${escapeText(step.end_week)} · ${escapeText(Math.round(step.hours || 0))} study hours</small></div>`;
    card.appendChild(head);
    const body = document.createElement('div'); body.className = 'step-body';
    const resource = step.resource;
    if (resource) {
      const href = safeUrl(resource.url);
      const title = href ? `<a href="${escapeText(href)}" target="_blank" rel="noopener noreferrer">${escapeText(resource.title)} ↗</a>` : escapeText(resource.title);
      body.innerHTML += `<p><span class="resource-label">Start here:</span> ${title} <span class="muted">· ${escapeText(resource.provider || '')}</span></p>`;
      if (step.study_note) body.innerHTML += `<p>${escapeText(step.study_note)}</p>`;
    } else body.innerHTML += '<p>No single resource meets all your constraints yet — try the alternatives below.</p>';
    if (step.completion_criteria) body.innerHTML += `<p><span class="resource-label">You’re ready to move on when:</span> ${escapeText(step.completion_criteria)}</p>`;
    const links = [...(step.alternatives || []), ...(step.search_links || [])].slice(0, 3);
    links.forEach((item) => { const href = safeUrl(item.url); if (href) body.innerHTML += `<p><a href="${escapeText(href)}" target="_blank" rel="noopener noreferrer">${escapeText(item.title || item.label || 'More learning resources')} ↗</a></p>`; });
    card.appendChild(body);
    const foot = document.createElement('div'); foot.className = 'step-foot'; foot.textContent = step.beyond_timeframe ? 'Optional stretch goal' : 'One focused step at a time'; card.appendChild(foot);
    content.appendChild(card);
  });
  (pathway.notes || []).forEach((text) => { const note=document.createElement('div'); note.className='summary-sub'; note.textContent=text; content.appendChild(note); });
}
function update(stateData, append=true) {
  state = stateData;
  if (state.session_id) saveSession(state.session_id);
  if (append) (state.messages || []).forEach((message) => appendMessage(message));
  if (append && state.voice_replies && state.messages?.length && 'speechSynthesis' in window) {
    stopSpeech();
    const utterance = new SpeechSynthesisUtterance(state.messages.join('. '));
    utterance.lang = 'en-NG'; window.speechSynthesis.speak(utterance);
  }
  renderChoices(state.choices);
  renderQuickActions(Boolean(state.goal));
  renderAttachments(state.attachments);
  renderPathway(state.pathway);
  renderProgress(state.progress, Boolean(state.progress_tracking), Boolean(state.goal));
  $('#crumb-goal').textContent = state.goal?.name || 'Find your direction';
  const known = $('#known-items'); known.replaceChildren();
  (state.known || []).forEach((item) => { const chip=document.createElement('span'); chip.className='known-chip'; chip.innerHTML=`${escapeText(item.label)} <b>${escapeText(item.value)}</b>`; known.appendChild(chip); });
  $('#context-count').textContent = String((state.known || []).length);
  if (!state.known?.length) { const empty=document.createElement('span'); empty.className='muted'; empty.textContent='Your answers will appear here as we chat.'; known.appendChild(empty); }
  const model = state.model || {};
  $('#model-name').textContent = model.enabled ? 'Groq key configured' : 'Rule-based guide';
  $('#model-detail').textContent = model.enabled ? `${model.used_today}/${model.daily_budget} model calls today` : 'Set GROQ_API_KEY to enable AI';
  $('#typing-status').textContent = model.enabled ? 'Your answers are used to personalize your plan' : 'You can explore without an API key';
  $('#voice-toggle').classList.toggle('on', Boolean(state.voice_replies));
}
async function perform(endpoint, payload, options={}) {
  if (busy || !state?.session_id) return;
  stopSpeech(); cancelRecording();
  busy = true; document.body.classList.add('loading');
  if (options.userText) appendMessage(options.userText, 'user');
  $('#typing-status').textContent = 'Your guide is responding…';
  try {
    const response = await fetch(endpoint, {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({session_id:state.session_id,...payload})});
    const data = await readApiResponse(response);
    if (!Array.isArray(data.messages)) throw new Error('The app returned an unexpected reply. Refresh the page and try again.');
    update(data);
    if (!data.messages.length) toast('Your choice was received, but the guide returned no reply. Please try another choice.');
  } catch (error) {
    toast(error.message || 'Could not connect to DomainBridge.');
    $('#typing-status').textContent = 'There was a problem getting a reply. You can try again.';
  }
  finally { busy=false; document.body.classList.remove('loading'); $('#message-input').focus(); }
}
$('#composer').addEventListener('submit', (event) => {
  event.preventDefault(); const input=$('#message-input'); const text=input.value.trim();
  if (!text || busy) return; appendMessage(text,'user'); input.value=''; input.style.height='auto'; perform('/api/message',{text});
});
$('#message-input').addEventListener('focus', stopSpeech);
$('#message-input').addEventListener('input', (event) => { const el=event.currentTarget; el.style.height='auto'; el.style.height=`${Math.min(el.scrollHeight,100)}px`; });
$('#message-input').addEventListener('keydown',(event)=>{if(event.key==='Enter'&&!event.shiftKey){event.preventDefault();$('#composer').requestSubmit();}});
$('#voice-toggle').addEventListener('click', async () => {
  if (!state?.session_id) return;
  const next = !state.voice_replies;
  if (!next) stopSpeech();
  await perform('/api/choice',{choice_id:`voice:${next?'on':'off'}`});
});
$('#stop-speaking').addEventListener('click', stopSpeech);
$('#skill-check-button').addEventListener('click',()=>perform('/api/choice',{choice_id:'progress:test'},{userText:'Check my starting skill levels'}));
$('#reset-button').addEventListener('click',()=>{localStorage.removeItem(sessionKey);window.location.reload();});
function setSidebarOpen(open) {
  document.body.classList.toggle('sidebar-expanded', open);
  document.body.classList.toggle('sidebar-collapsed', !open);
  const button = $('#sidebar-toggle');
  button.setAttribute('aria-expanded', String(open));
  button.setAttribute('aria-label', open ? 'Close workspace sidebar' : 'Open workspace sidebar');
}
function setJourneyOpen(open) {
  document.body.classList.toggle('journey-open', open);
  document.body.classList.toggle('journey-collapsed', !open);
  const button = $('#journey-toggle');
  button.setAttribute('aria-expanded', String(open));
  button.setAttribute('aria-label', open ? 'Hide learning path' : 'Show learning path');
}
$('#sidebar-toggle').addEventListener('click',()=>setSidebarOpen(!document.body.classList.contains('sidebar-expanded')));
$('#sidebar-scrim').addEventListener('click',()=>setSidebarOpen(false));
$('#journey-toggle').addEventListener('click',()=>setJourneyOpen(!document.body.classList.contains('journey-open')));
$('#nav-chat').addEventListener('click',()=>{setSidebarOpen(false);$('#message-input').focus();});
$('#nav-journey').addEventListener('click',()=>{setSidebarOpen(false);setJourneyOpen(true);$('#journey').scrollIntoView({behavior:'smooth',block:'start'});});

if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
  micButton.disabled = true; micButton.title = 'Voice recording is not supported by this browser';
}
async function transcribeRecording(blob) {
  if (!state?.session_id) return;
  busy = true; document.body.classList.add('loading');
  $('#typing-status').textContent = 'Transcribing your recording…';
  try {
    const form = new FormData(); form.append('session_id', state.session_id);
    const ext = blob.type.includes('mp4') ? 'm4a' : 'webm';
    form.append('audio', blob, `answer.${ext}`);
    const response = await fetch('/api/transcribe', {method:'POST', body:form});
    const data = await readApiResponse(response);
    appendMessage(data.text, 'user');
  } catch (error) {
    toast(error.message || 'Voice input failed. Please try typing your answer.');
    $('#typing-status').textContent = 'Voice input failed; you can type your answer instead.';
    return;
  } finally {
    busy = false; document.body.classList.remove('loading');
  }
  await perform('/api/message', {text: $('#messages .message.user:last-child')?.textContent || ''});
}
micButton.addEventListener('click', async () => {
  if (busy) return;
  if (recorder?.state === 'recording') { recorder.stop(); return; }
  stopSpeech(); cancelRecording();
  const token = ++recordingToken;
  try {
    const stream = await navigator.mediaDevices.getUserMedia({audio:true});
    if (token !== recordingToken) { stream.getTracks().forEach((track) => track.stop()); return; }
    recordingStream = stream;
    const chunks = [];
    const activeRecorder = new MediaRecorder(stream);
    recorder = activeRecorder;
    activeRecorder.addEventListener('dataavailable', (event) => { if (event.data.size) chunks.push(event.data); });
    activeRecorder.addEventListener('stop', () => {
      const shouldSend = token === recordingToken;
      const blob = new Blob(chunks, {type:activeRecorder.mimeType || 'audio/webm'});
      stream.getTracks().forEach((track) => track.stop());
      if (recordingStream === stream) recordingStream = null;
      micButton.classList.remove('recording'); micButton.textContent = '🎙'; micButton.title = 'Record an answer';
      if (shouldSend && blob.size) transcribeRecording(blob);
    }, {once:true});
    activeRecorder.start(); micButton.classList.add('recording'); micButton.textContent = '■'; micButton.title = 'Stop recording';
    $('#typing-status').textContent = 'Recording… click ■ when you are done.';
  } catch (error) {
    toast(error.name === 'NotAllowedError' ? 'Allow microphone access in your browser, then try again.' : 'Could not start the microphone. You can type your answer instead.');
  }
});

(async function start() {
  try {
    const sid=getSavedSession();
    const response=await fetch(`/api/session${sid?`?session_id=${encodeURIComponent(sid)}`:''}`);
    const data=await readApiResponse(response); update(data);
  } catch { toast('Could not reach the app server. Check that the local server is running.'); }
})();
