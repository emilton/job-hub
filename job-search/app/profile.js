(() => {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const form = $('profile-form');
  let settings = null;
  let dirty = false;
  let editing = false;
  let saving = false;
  const numeric = new Set(['salaryTarget', 'salaryMinimum', 'commuteMinutes']);

  function show() {
    editing = true;
    $('profile-view').hidden = false;
    document.body.dataset.profileOpen = 'true';
    $('profile-title').textContent = settings?.completed ? 'Your search preferences' : 'Find work you want to do';
    $('cancel-profile').hidden = !settings?.completed;
    $('save-profile').textContent = settings?.completed ? 'Save preferences' : 'Save and run first search';
    $('profile-title').setAttribute('tabindex', '-1');
    $('profile-title').focus();
  }

  function hide() {
    editing = false;
    $('profile-view').hidden = true;
    document.body.dataset.profileOpen = 'false';
    $('edit-profile').focus();
  }

  function fill() {
    if (!settings) return;
    for (const element of form.elements) {
      if (element.name) element.value = settings[element.name] ?? '';
    }
    if (!settings.completed) form.elements.timezone.value = Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
    $('resume-current').textContent = settings.resume?.name ? `· ${settings.resume.name}` : '';
    $('profile-resume').required = !settings.resume;
    $('profile-resume').value = '';
    dirty = false;
  }

  function update(next) {
    const changed = settings?.revision !== next.settings?.revision;
    settings = next.settings;
    if (!dirty && changed) fill();
    const nav = $('official-resumes');
    nav.replaceChildren();
    if (settings?.resumeLinks?.length) {
      const label = document.createElement('strong'); label.textContent = 'Saved résumés'; nav.append(label);
      for (const resume of settings.resumeLinks) {
        const link = document.createElement('a');
        link.textContent = resume.label;
        link.href = resume.url;
        nav.append(link);
      }
    }
    nav.hidden = !nav.childElementCount;
    if (!settings?.completed && !editing) show();
  }

  async function request(path, value) {
    const response = await fetch(path, {method:'POST', credentials:'same-origin', headers:{'Content-Type':'application/json'}, body:JSON.stringify(value)});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'The request could not finish.');
    return data;
  }

  async function fileData(file) {
    if (file.size > 8_000_000) throw new Error('Choose a résumé up to 8 MB.');
    const bytes = new Uint8Array(await file.arrayBuffer());
    let binary = '';
    for (let offset = 0; offset < bytes.length; offset += 32768) binary += String.fromCharCode(...bytes.subarray(offset, offset + 32768));
    return {name:file.name, content:btoa(binary)};
  }

  form.addEventListener('input', () => { dirty = true; });
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    if (saving || !settings) return;
    saving = true;
    $('save-profile').disabled = true;
    $('profile-error').hidden = true;
    const initial = !settings.completed;
    try {
      const value = {revision:settings.revision};
      for (const [key, entry] of new FormData(form)) value[key] = numeric.has(key) ? (entry === '' ? null : Number(entry)) : entry;
      const file = $('profile-resume').files[0];
      if (file) value.resumeUpload = await fileData(file);
      let next = await request('/api/js/profile', value);
      dirty = false;
      window.dispatchEvent(new CustomEvent('jobhub:updated', {detail:next}));
      fill();
      hide();
      if (initial) {
        window.dispatchEvent(new CustomEvent('jobhub:searchpending', {detail:true}));
        next = await request('/api/js/search', {});
        window.dispatchEvent(new CustomEvent('jobhub:updated', {detail:next}));
      }
    } catch (error) {
      $('profile-error').textContent = error.message;
      $('profile-error').hidden = false;
      if (!editing) show();
    } finally {
      window.dispatchEvent(new CustomEvent('jobhub:searchpending', {detail:false}));
      saving = false;
      $('save-profile').disabled = false;
    }
  });
  $('edit-profile').addEventListener('click', () => { if (!dirty) fill(); show(); });
  $('cancel-profile').addEventListener('click', () => { fill(); $('profile-error').hidden = true; hide(); });
  window.addEventListener('jobhub:state', (event) => update(event.detail));
  $('close-application-handoff').addEventListener('click', () => $('application-handoff').close());
  $('copy-application-prompt').addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText($('application-prompt').value);
      $('handoff-status').textContent = 'Prompt copied.';
    } catch {
      $('application-prompt').select();
      $('handoff-status').textContent = 'Select and copy the prompt above.';
    }
  });
  window.JobProfile = {
    application(job) {
      $('application-prompt').value = `Read AGENTS.md and the current export from python3 job-search/tools/export_context.py. Help me prepare an application for ${job.title} at ${job.employer}, saved job ID ${job.id}. Posting: ${job.sourceUrl || job.applicationUrl}. ${settings?.applicationGuidance || 'Use my saved résumé and candidate-edited sources.'} Explain supported matches and material gaps, ask useful questions, and preserve my edits. Do not submit an application or contact the employer.`;
      $('handoff-status').textContent = '';
      $('application-handoff').showModal();
    }
  };
})();
