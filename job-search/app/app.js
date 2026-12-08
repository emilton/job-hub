(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const elements = {
    recommended: $('recommendation-list'), applied: $('applied-list'), archived: $('archived-list'), notice: $('notice'),
    noticeMessage: $('notice-message'), search: $('job-search'), posting: $('posting-filter'),
    refresh: $('refresh-jobs'), checked: $('checked-date'), feedDot: $('feed-dot'),
    summary: $('freshness-summary'), schedule: $('schedule-summary'), profile: $('profile-details'),
    order: $('job-order'), mapPanel: $('map-panel'), positionMap: $('position-map'), mapRefresh: $('refresh-map'),
    runSearch: $('run-search'), searchStatus: $('search-run-status'),
  };
  const cardCache = new Map();
  const postingCache = new Map();
  const mutations = new Set();
  let state = null;
  let searchPending = false;
  let pollTimer = null;
  let requestInProgress = false;
  let disposed = false;
  let loadFailed = false;
  let previousActiveGeneration = new Map();
  let dataEpoch = 0;
  let pendingFocus = null;
  let detailSignature = '';
  let activeDetailId = null;
  let browseScroll = 0;
  const tabs = ['main', 'other', 'map'];
  const tabHashes = {main:'#recommendations', other:'#other-positions', map:'#map'};
  const tabId = (tab) => tab === 'map' ? 'map-tab' : `${tab}-positions-tab`;
  let activeRegister = window.location.hash === tabHashes.other ? 'other' : 'main';
  let activeTab = (window.location.hash === tabHashes.map || (selectedJobId() !== null && history.state?.jsReturnToMap)) ? 'map' : activeRegister;
  const registerScroll = {main:0, other:0};
  let positionMapLoad = null;
  let lastMapEntry = null;
  const employeeScore = /\b([0-5](?:\.\d+)?)\s*\/\s*5\b/;

  function text(value, fallback = '') {
    if (typeof value === 'string' || typeof value === 'number') return String(value).trim() || fallback;
    if (Array.isArray(value)) return value.map((item) => text(item)).filter(Boolean).join(' · ') || fallback;
    return fallback;
  }

  function node(tag, className, content) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (content !== undefined) element.textContent = text(content);
    return element;
  }

  function safeUrl(value) {
    if (typeof value !== 'string' || !value.trim()) return null;
    try {
      const url = new URL(value, window.location.href);
      return ['http:', 'https:'].includes(url.protocol) ? url.href : null;
    } catch { return null; }
  }

  function link(label, url, className) {
    const href = safeUrl(url);
    if (!href) return null;
    const anchor = node('a', className, label);
    anchor.href = href;
    anchor.target = '_blank';
    anchor.rel = 'noopener noreferrer';
    anchor.append(node('span', 'js-sr-only', ' (opens in a new tab)'));
    return anchor;
  }

  function formatDate(value, fallback = 'Unknown') {
    const source = text(value);
    if (!source) return fallback;
    const date = new Date(/^\d{4}-\d{2}-\d{2}$/.test(source) ? `${source}T12:00:00Z` : source);
    if (Number.isNaN(date.getTime())) return fallback;
    return new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric', year: 'numeric', timeZone: state?.settings?.timezone || 'UTC' }).format(date);
  }

  function dateKey(value) {
    const date = new Date(text(value));
    return Number.isNaN(date.getTime()) ? 0 : date.getTime();
  }

  function button(label, action, job, className = 'js-button js-button-secondary') {
    const control = node('button', className, label);
    control.type = 'button';
    control.dataset.action = action;
    control.dataset.id = text(job.id);
    control.dataset.focus = `${job.id}:${action}:`;
    control.setAttribute('aria-label', `${label} for ${text(job.title, 'this role')} at ${text(job.employer, 'this company')}`);
    if (mutations.size) control.disabled = true;
    return control;
  }

  function starButton(job) {
    const control = button(job.starred ? 'Unstar' : 'Star', 'star', job, 'js-star-button');
    control.setAttribute('aria-pressed', String(Boolean(job.starred)));
    control.title = job.starred ? 'Remove this star' : 'Keep near the top and guide future recommendations';
    const icon = node('span', '', job.starred ? '★' : '☆'); icon.setAttribute('aria-hidden', 'true');
    control.replaceChildren(icon, node('span', '', job.starred ? 'Starred' : 'Star'));
    return control;
  }

  function notify(message, tone = 'success') {
    elements.noticeMessage.textContent = message;
    elements.notice.dataset.tone = tone;
    elements.notice.hidden = false;
  }

  function generations(job) { return Array.isArray(job.generation) ? job.generation : []; }
  function isActive(item) { return ['queued', 'running'].includes(item.status); }
  function hasGeneration() { return Boolean(state && state.jobs.some((job) => generations(job).some(isActive))); }
  function registerOf(job) { return job.register === 'other' ? 'other' : 'main'; }
  function hasSearch() { return searchPending || Boolean(state?.searchRun && isActive(state.searchRun)); }

  function postingCategory(job) {
    const status = text(job.postingStatus).toLowerCase();
    if (/closed|expired|removed|unavailable|no longer|filled/.test(status)) return 'closed';
    if (/unknown|unverified|not verified|not checked|unconfirmed/.test(status)) return 'unknown';
    if (/\bopen\b|\bactive\b|accepting|verified/.test(status)) return 'open';
    return 'unknown';
  }

  function matches(job) {
    const query = elements.search.value.trim().toLocaleLowerCase();
    const corpus = [job.employer, job.title, job.requisition, job.location, job.highlight, job.uncertainty,
      job.nextQuestion, job.explorationReason, job.summary?.description, ...(job.summary?.qualifications || []), ...Object.values(job.assessments || {}), ...(job.evidence || []).map((item) => `${text(item.label)} ${text(item.note)}`)]
      .map((part) => text(part)).join(' ').toLocaleLowerCase();
    return (!query || corpus.includes(query)) && (elements.posting.value === 'all' || postingCategory(job) === elements.posting.value);
  }

  function addProfile(label, value) {
    const item = node('div');
    item.append(node('dt', '', label), node('dd', '', text(value, 'Unknown')));
    elements.profile.append(item);
  }

  function renderFreshness() {
    const freshness = state.freshness || {};
    const checked = formatDate(freshness.checkedOn, 'Not yet verified');
    elements.checked.textContent = freshness.checkedOn ? `Last searched ${checked}` : 'Ready for your first search';
    elements.summary.textContent = text(freshness.summary, 'Run search to find jobs that match your preferences.');
    const schedule = text(freshness.schedule);
    const scheduleStatus = text(freshness.scheduleStatus);
    elements.schedule.textContent = [schedule, /^active$/i.test(scheduleStatus) ? '' : scheduleStatus].filter(Boolean).join(' · ') || 'Run search whenever you want new findings.';
    const today = new Intl.DateTimeFormat('en-CA', { timeZone: state?.settings?.timezone || 'UTC', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date());
    const checkedDay = text(freshness.checkedOn).slice(0, 10);
    const manual = scheduleStatus === 'Manual';
    const explicitStale = !manual && /stale|overdue|failed|interrupted|not running|inactive/i.test(scheduleStatus);
    elements.feedDot.dataset.state = !checkedDay ? 'not-started' : explicitStale || (!manual && checkedDay < today) ? 'stale' : 'current';
    if (checkedDay && (explicitStale || (!manual && checkedDay < today))) elements.checked.textContent += ' · due for an update';
    const profile = state.profile || {};
    elements.profile.replaceChildren();
    addProfile('Base pay', profile.baseTarget);
    addProfile('Commute', profile.commuteTarget);
    addProfile('Arrival', profile.arrivalWindow);
    addProfile('Scope', profile.scope);
    if (profile.version) addProfile('Profile', profile.version);
    if (profile.resilience) addProfile('Resilience', profile.resilience);
    const run = state.searchRun;
    const busy = hasSearch();
    $('search-progress').hidden = !busy;
    elements.runSearch.dataset.searching = String(busy);
    elements.runSearch.setAttribute('aria-busy', String(busy));
    if (busy && !freshness.checkedOn) elements.checked.textContent = 'Search in progress';
    elements.runSearch.disabled = busy || !state.settings?.completed;
    const searchLabel = busy ? 'Searching…' : 'Run search';
    if (elements.runSearch.textContent !== searchLabel) elements.runSearch.textContent = searchLabel;
    elements.searchStatus.hidden = !run || (run.status === 'complete' && formatDate(run.endedAt) !== checked);
    if (run) {
      elements.searchStatus.dataset.state = run.status;
      $('search-run-indicator').hidden = !busy;
      let message = busy ? 'Searching both registers…' : `Search needs attention: ${text(run.error || run.message)}`;
      if (run.status === 'complete') {
        const counts = run.counts || {};
        if (Number.isInteger(counts.inserted)) {
          const additions = counts.inserted ? `${counts.inserted} new ${counts.inserted === 1 ? 'position' : 'positions'} · ${counts.addedMain || 0} main, ${counts.addedOther || 0} other` : '';
          const updates = counts.updated ? `${counts.updated} saved ${counts.updated === 1 ? 'position' : 'positions'} updated` : '';
          message = [additions, updates].filter(Boolean).join(' · ') || 'No new positions';
        } else message = text(run.message, 'Search complete');
      }
      if ($('search-run-message').textContent !== message) $('search-run-message').textContent = message;
    }
  }

  function companyFacts(job) {
    const facts = node('div', 'js-company-facts');
    const size = node('div');
    size.append(node('span', 'js-fact-label', 'Company size'), node('span', 'js-fact-value', text(job.size?.label, 'Unknown')));
    if (job.size?.detail) size.append(node('span', 'js-fact-detail', job.size.detail));
    const sizeSource = link('Size source ↗', job.size?.sourceUrl);
    if (sizeSource) { const detail = node('span', 'js-fact-detail'); detail.append(sizeSource); size.append(detail); }
    const rating = node('div');
    rating.append(node('span', 'js-fact-label', 'Employee rating'), ratingText(text(job.rating?.display, 'Unknown'), 'js-fact-value'));
    if (job.rating?.detail) rating.append(node('span', 'js-fact-detail', job.rating.detail));
    rating.append(node('span', 'js-fact-detail', `Rating checked: ${formatDate(job.rating?.checkedOn)}`));
    facts.append(size, rating);
    return facts;
  }

  function ratingText(value, className) {
    const label = node('span', className);
    let end = 0;
    for (const match of value.matchAll(new RegExp(employeeScore, 'g'))) {
      label.append(document.createTextNode(value.slice(end, match.index)));
      label.append(node('span', Number(match[1]) < 3 ? 'js-rating-low' : '', match[0]));
      end = match.index + match[0].length;
    }
    label.append(document.createTextNode(value.slice(end)));
    return label;
  }

  function decisionNote(job) {
    if (!job.uncertainty && !job.nextQuestion) return null;
    const note = node('div', 'js-decision-note');
    if (job.uncertainty) { const p = node('p'); p.append(node('strong', '', 'Still to verify:'), document.createTextNode(` ${text(job.uncertainty)}`)); p.className = 'js-note-line'; note.append(p); }
    if (job.nextQuestion) { const p = node('p'); p.append(node('strong', '', 'Next question:'), document.createTextNode(` ${text(job.nextQuestion)}`)); p.className = 'js-note-line'; note.append(p); }
    return note;
  }

  function evidenceDetails(job) {
    const evidence = Array.isArray(job.evidence) ? job.evidence : [];
    const details = node('details', 'js-evidence');
    details.dataset.detail = `${job.id}:evidence`;
    const summary = node('summary', '', evidence.length ? `Sources & evidence (${evidence.length})` : 'Sources & evidence');
    const list = node('ul', 'js-evidence-list');
    evidence.forEach((item) => {
      const row = node('li');
      row.append(link(text(item.label, 'Source'), item.url) || node('strong', '', text(item.label, 'Source')));
      if (item.note) row.append(node('p', '', item.note));
      row.append(node('span', 'js-evidence-date', `Checked ${formatDate(item.checkedOn)}`));
      list.append(row);
    });
    if (!evidence.length) list.append(node('li', '', 'No supporting evidence has been recorded for this role yet.'));
    details.append(summary, list);
    return details;
  }

  function sourceLinks(job) {
    const links = node('div', 'js-card-links');
    const application = link('Application page ↗', job.applicationUrl || job.sourceUrl);
    links.append(application || node('span', 'js-missing-link', 'Application link unknown'));
    const source = safeUrl(job.sourceUrl);
    if (source && source !== safeUrl(job.applicationUrl || job.sourceUrl)) links.append(link('Job source ↗', job.sourceUrl));
    const review = link('Glassdoor ↗', job.reviewUrl || job.rating?.url);
    links.append(review || node('span', 'js-missing-link', 'Glassdoor link unknown'));
    const maps = link('Google Maps ↗', job.mapsUrl);
    links.append(maps || node('span', 'js-missing-link', 'Map link unknown'));
    return links;
  }

  function generationStatus(job) {
    const records = generations(job);
    if (!records.length) return null;
    const latest = new Map();
    records.forEach((item) => {
      const current = latest.get(item.kind);
      if (!current || (isActive(item) && !isActive(current))) latest.set(item.kind, item);
    });
    const list = node('ul', 'js-generation-list');
    list.setAttribute('aria-label', 'Document generation status');
    for (const item of latest.values()) {
      const row = node('li');
      row.dataset.status = text(item.status);
      if (isActive(item)) row.append(node('span', 'js-progress-dot'));
      const title = item.kind === 'cover-letter' ? 'Cover letter' : item.kind === 'resume' ? 'Resume' : 'Document';
      row.append(node('strong', '', `${title}: ${text(item.status, 'unknown')}`));
      const message = text(item.error || item.message);
      if (message) row.append(document.createTextNode(` — ${message}`));
      list.append(row);
    }
    return list;
  }

  function downloads(job) {
    const docs = Array.isArray(job.documents) ? job.documents : [];
    if (!docs.length) return null;
    const links = node('div', 'js-downloads');
    links.setAttribute('aria-label', 'Generated documents');
    docs.forEach((doc) => {
      const label = text(doc.label, doc.kind === 'cover-letter' ? 'Cover letter' : doc.kind === 'resume' ? 'Resume' : 'Document');
      const download = link(`↓ ${label}`, doc.url);
      if (download) links.append(download);
    });
    return links.childElementCount ? links : null;
  }

  function appendOptional(parent, child) { if (child) parent.append(child); }

  function overview(job) {
    const saved = job.summary || {};
    const count = text(job.size?.detail).match(/\b[\d,]+\s*[–~−-]\s*[\d,]+\b/);
    return {
      companySize: text(saved.companySize, count?.[0] || text(job.size?.label, 'Unknown')),
      employeeRating: text(saved.employeeRating, text(job.rating?.display, 'Unavailable')),
      basePay: text(saved.basePay, 'Unconfirmed'),
      description: text(saved.description, text(job.assessments?.work, 'Job description not saved. See the employer posting.')),
      qualifications: Array.isArray(saved.qualifications) && saved.qualifications.length ? saved.qualifications : ['Listed qualifications not saved; see the employer posting.'],
    };
  }

  function qualificationList(items) {
    const list = node('ul', 'js-listed-qualifications');
    items.forEach((item) => list.append(node('li', '', item)));
    return list;
  }

  function companyCard(job) {
    const company = job.company || {};
    const card = node('div', 'js-company-card');
    const square = node('span', 'js-company-logo');
    const initials = text(job.employer).replace(/[^\p{L}\p{N} ]/gu, ' ').split(/\s+/).filter(Boolean).slice(0, 2).map((word) => word[0]).join('').toUpperCase();
    square.textContent = initials || '•';
    square.setAttribute('aria-hidden', 'true');
    if (typeof company.logo === 'string' && /^\/js\/logos\/[a-z0-9][a-z0-9_-]*\.(svg|png|gif|webp|jpg|jpeg)$/.test(company.logo)) {
      const logo = node('img'); logo.src = company.logo; logo.alt = ''; logo.loading = 'lazy';
      logo.addEventListener('error', () => square.replaceChildren(document.createTextNode(initials || '•')), {once:true});
      square.replaceChildren(logo);
    }
    card.append(square);
    return card;
  }

  function roleHeading(job, headingTag) {
    const row = node('div', 'js-role-heading');
    const title = node('div', 'js-role-title');
    const heading = node(headingTag, '', job.title);
    if (headingTag === 'h1') heading.tabIndex = -1;
    title.append(heading, node('p', 'js-company-name', job.employer));
    row.append(title, companyCard(job), node('p', 'js-summary-location', job.location));
    return row;
  }

  function companyDescription(job, headingTag = 'h4') {
    const section = node('div', 'js-company-description');
    section.append(node(headingTag, '', 'The company'), node('p', '', text(job.company?.description, 'Company description not yet saved.')));
    section.append(node('p', 'js-summary-company-size', overview(job).companySize));
    return section;
  }

  function resilienceDetails(job) {
    const result = job.resilience || {};
    const score = result.score || {};
    const model = state.resilienceModel || {};
    const section = node('section', 'js-resilience-details');
    const header = node('div', 'js-resilience-heading');
    header.append(node('h2', '', 'Resilience'), node('strong', 'js-resilience-total', text(score.display, 'Not assessed')));
    section.append(header, node('p', 'js-resilience-context', `${text(score.status, 'Not assessed')} · ${score.assessedFactors || 0}/4 factors assessed · ${score.coverage || 0}% covered by weight · Assessed ${formatDate(result.assessedOn)}.`));
    if (result.headline) section.append(node('p', 'js-resilience-headline', result.headline));
    const factors = node('div', 'js-factor-list');
    (model.factors || []).forEach((definition) => {
      const factor = result.factors?.[definition.id] || {};
      const row = node('div', 'js-factor-row');
      const label = node('div'); label.append(node('strong', '', definition.label), node('span', '', `${definition.weight}% weight`));
      const displayGrade = definition.id === 'ai' ? aiMetric(job).value : factor.grade;
      const scale = definition.id === 'ai' ? 5 : 4;
      const grade = node('strong', 'js-factor-grade', Number.isInteger(factor.grade) ? `${displayGrade}/${scale}` : 'Unknown');
      if (Number.isInteger(factor.grade)) label.append(node('span', '', `${definition.weight} × ${displayGrade} ÷ ${scale} = ${definition.weight * factor.grade / 4} points`));
      const evidence = node('div', 'js-factor-evidence');
      evidence.append(node('p', '', text(factor.rationale, 'Evidence has not been assessed.')));
      (factor.evidence || []).forEach((source) => {
        const line = node('div', 'js-factor-source');
        appendOptional(line, link(text(source.label, 'Source'), source.url));
        line.append(node('span', '', ` · ${text(source.asOf, 'Undated')} · checked ${formatDate(source.checkedOn)}`));
        evidence.append(line);
      });
      row.append(label, grade, evidence); factors.append(row);
    });
    section.append(factors);
    if (result.watchItems?.length) {
      const watch = node('div', 'js-resilience-watch');
      watch.append(node('h3', '', 'Questions to resolve'), qualificationList(result.watchItems)); section.append(watch);
    }
    const method = node('details', 'js-resilience-method');
    method.dataset.detail = `${job.id}:resilience-method`;
    method.append(node('summary', '', 'How this score works'));
    method.append(node('p', '', text(model.description)), node('p', '', `Working horizon: ${text(model.horizon)}. Grades: ${(model.anchors || []).join('; ')}.`),
      node('p', '', 'Each known grade contributes its weight × grade ÷ 4. A complete score sums the four contributions. Resilience order uses the lower end of a partial range; unassessed roles stay last.'),
      node('p', '', 'AI resilience is displayed on a 0–5 scale: the saved evidence grade ÷ 4 × 5. For its weighted contribution, divide the displayed AI score by 5. This rescaling preserves the assessment and overall index; unknown evidence remains unassessed.'),
      node('p', '', text(model.unknowns)), node('p', '', text(model.preference)),
      node('p', '', 'AI task exposure, economic conditions and sector appeal are separate from a guarantee of employment. These scores do not replace the people, work, pay, commute or start-eligibility assessments.'));
    (model.sources || []).forEach((source) => { const p = node('p'); appendOptional(p, link(source.label, source.url)); method.append(p); });
    section.append(method);
    return section;
  }

  function summaryCard(job, latest) {
    const applied = job.status === 'applied';
    const info = overview(job);
    const row = node('article', job.status === 'recommended' ? 'js-summary-card' : 'js-summary-card js-summary-applied');
    row.dataset.job = text(job.id);
    const open = node('a', 'js-summary-open');
    open.href = `#job/${encodeURIComponent(job.id)}`;
    open.dataset.id = text(job.id);
    open.dataset.focus = `${job.id}:open:`;
    open.setAttribute('aria-label', `View full details for ${text(job.title)} at ${text(job.employer)}`);
    const top = node('div', 'js-summary-top');
    if (latest) top.append(node('span', 'js-latest-badge', 'Latest'));
    if (registerOf(job) === 'other') top.append(node('span', 'js-exploration-badge', 'Other Positions'));
    if (applied) top.append(node('span', 'js-applied-label', `Applied · ${formatDate(job.appliedOn, 'date unknown')}`));
    if (top.childElementCount) open.append(top);
    open.append(roleHeading(job, 'h3'), summaryMetrics(job));
    appendOptional(open, explorationNote(job));
    if (job.status === 'recommended') {
      const body = node('div', 'js-summary-body');
      const description = node('div'); description.append(node('h4', '', 'The job'), node('p', '', info.description), companyDescription(job));
      const qualifications = node('div'); qualifications.append(node('h4', '', 'Listed qualifications'), qualificationList(info.qualifications));
      body.append(description, qualifications);
      open.append(body);
    }
    const foot = node('div', 'js-summary-foot');
    const detailsLink = node('a', 'js-summary-detail-link', 'View full details →');
    detailsLink.href = open.href;
    foot.append(detailsLink, node('span', 'js-summary-date', `Checked ${formatDate(job.checkedOn)}`), jobActions(job));
    row.classList.toggle('js-is-starred', Boolean(job.starred));
    row.append(open, foot);
    return row;
  }

  function jobDescription(job) {
    const info = overview(job);
    const section = node('section', 'js-job-description');
    const description = node('div'); description.append(node('h2', '', 'The job'), node('p', '', info.description), companyDescription(job, 'h2'));
    const qualifications = node('div'); qualifications.append(node('h2', '', 'Listed qualifications'), qualificationList(info.qualifications));
    section.append(description, qualifications);
    const source = link('Company website ↗', job.company?.website);
    if (source) { const p = node('p', 'js-company-source'); p.append(source, document.createTextNode(` · ${text(job.company?.sector)} · checked ${formatDate(job.company?.checkedOn)}`)); description.append(p); }
    return section;
  }

  function disclosure(job, key, title, subtitle, ...children) {
    const details = node('details', 'js-detail-disclosure');
    details.id = `job-${key}`;
    details.dataset.detail = `${job.id}:${key}`;
    const summary = node('summary');
    const label = node('span', 'js-disclosure-label');
    label.append(node('strong', '', title), typeof subtitle === 'string' ? node('span', '', subtitle) : subtitle);
    const icon = node('span', 'js-disclosure-icon', '+'); icon.setAttribute('aria-hidden', 'true');
    summary.append(label, icon);
    const body = node('div', 'js-disclosure-body');
    children.filter(Boolean).forEach((child) => body.append(child));
    details.append(summary, body);
    return details;
  }

  function routeMiles(job) {
    const commute = text(job.assessments?.commute);
    // Several routes may be documented. The commute card uses the first assessed route.
    const route = /(?<![\d.,])(\d+(?:\.\d+)?)\s*(?:mi|miles?)\b/gi;
    for (const match of commute.matchAll(route)) {
      if (/\b(?:within|radius of|target of|up to)\s*$/i.test(commute.slice(0, match.index))) continue;
      if (/^\s*(?:radius|of travel|per (?:week|month|year)|round[- ]trip)\b/i.test(commute.slice(match.index + match[0].length))) continue;
      return Number(match[1]);
    }
    return null;
  }

  function commuteMetric(job) {
    const value = text(job.assessments?.commute);
    const proxy = /\b(?:city(?:[- ]center)?|town(?:[- ]center)?|neighborhood)\s+proxy\b/i.test(value) ? 'City proxy'
      : /\b(?:HQ|headquarters)\b[^.;]{0,40}\bproxy\b|\bproxy\b[^.;]{0,40}\b(?:HQ|headquarters)\b/i.test(value) ? 'HQ proxy'
      : /\bproxy\b|\bassigned (?:building|site|worksite) (?:is )?unconfirmed\b/i.test(value) ? 'Facility proxy' : '';
    const duration = [...value.matchAll(/(?:\d+\s*(?:[–−-]|to)\s*)?\d+\s*(?:minutes?|mins?)\b/gi)].find((match) => {
      const before = value.slice(0, match.index);
      if (/\b(?:under|below|within|over|above|beyond|preferred|target(?: of)?|threshold(?: of)?)\s*$/i.test(before)) return false;
      const after = value.slice(match.index + match[0].length);
      return /[–−-]|\bto\b/.test(match[0]) || /\b(?:about|around|approximately|typically|estimate|proxy)[:\s]*$/i.test(before) || /^\s*(?:one[- ]way|to\b)/i.test(after);
    });
    if (duration) {
      const qualifiers = [];
      if (proxy) qualifiers.push(proxy);
      if (/historical|prior |not rechecked|not.*current forecast/i.test(value)) qualifiers.push('Historical estimate');
      else qualifiers.push(/morning|\b0?8:[0-5]\d\b|8\s*[–−-]\s*9\s*am/i.test(value) ? 'Morning estimate' : 'Route estimate');
      return {value:duration[0].replace(/minutes?|mins?/i, 'min'), note:qualifiers.join(' · ')};
    }
    if (/remote|no routine office commute/i.test(value)) return {value:'Remote / conditional', note:'Travel and attendance need checking'};
    return {value:'Unconfirmed', note:'Worksite or route still to verify'};
  }

  function aiMetric(job) {
    const grade = job.resilience?.factors?.ai?.grade;
    const assessed = Number.isInteger(grade) && grade >= 0 && grade <= 4;
    const labels = ['Severe exposure', 'Exposed', 'Mixed', 'Comparatively durable', 'Strong supported case'];
    const value = assessed ? grade * 5 / 4 : null;
    return {value, display:assessed ? `${value} / 5` : 'Not assessed', note:assessed ? labels[grade] : 'Task evidence not yet assessed'};
  }

  function jobMetrics(job) {
    const info = overview(job);
    const commute = commuteMetric(job);
    const pay = basePayMetric(info.basePay);
    const rating = info.employeeRating.match(employeeScore);
    const reviews = info.employeeRating.match(/[\d,]+\s+reviews?/i);
    const ai = aiMetric(job);
    const miles = routeMiles(job);
    const routeNote = miles === null ? commute.note : `${miles} mi · ${commute.note}`;
    return [
      ['Commute', commute.value, routeNote, 'commute'],
      ['Base pay', pay.value, pay.note, 'pay'],
      ['Company rating', rating?.[0] || 'Unavailable', rating ? `${reviews?.[0] || 'Employee reviews'} · companywide` : 'Employee rating not verified', 'company', rating && Number(rating[1]) < 3],
      ['AI resilience', ai.display, ai.note, 'resilience'],
    ];
  }

  function basePayMetric(label) {
    const unconfirmed = {value:'Unconfirmed', note:'Base salary not established'};
    const amount = label.match(/^(?:(starting at|from|up to|senior|(?:[A-Z]\d+\s+)?(?:annual\s+)?base(?: pay| salary)?)[:\s]+)?(\$\s?\d[\d,]*(?:\.\d+)?[Kk]?(?:\s*(?:[–−-]|to)\s*\$?\s?\d[\d,]*(?:\.\d+)?[Kk]?)?)/i);
    if (!amount) return unconfirmed;
    const suffix = label.slice(amount[0].length);
    if (suffix.startsWith('+') && !amount[1]) return unconfirmed;
    const qualifier = suffix.replace(/^[\s·;,+]+/, '');
    if (/^(?:target|goal|desired|preferred)\b|\bestimat(?:e|ed)\b|\bbase(?:\s+(?:pay|salary|component|label))?\s+(?:is\s+)?(?:unknown|unconfirmed|not (?:confirmed|established)|needs confirmation)\b|\bconfirm\s+(?:annual\s+)?base\b/i.test(qualifier)) return unconfirmed;
    if (/^(?:(?:annual|total)\s+)?compensation\b/i.test(qualifier) && !/\bbase\b/i.test(amount[1] || '')) return unconfirmed;
    const prefix = /^(?:starting at|from)$/i.test(amount[1]) ? 'From ' : /^up to$/i.test(amount[1]) ? 'Up to ' : '';
    const level = amount[1]?.match(/^(?:[A-Z]\d+|senior)\b/i)?.[0];
    const note = [level && `${level} base`, qualifier].filter(Boolean).join(' · ');
    // In "$80–150K" the trailing unit applies to both ends of the published range.
    const bounds = amount[2].match(/[\d,]+(?:\.\d+)?[Kk]?/g);
    const first = bounds[0];
    const dollars = Number.parseFloat(first.replaceAll(',', ''));
    const thousands = /k$/i.test(first) || (dollars < 1000 && /k$/i.test(bounds[1] || ''));
    const floor = dollars * (thousands ? 1000 : 1);
    const nonAnnual = /(?:\/\s*(?:hr|h|hour|mo|wk)|\b(?:hourly|monthly|weekly|per\s+(?:hour|month|week))\b)/i.test(qualifier);
    const lowerBound = prefix === 'Up to ' || nonAnnual ? null : floor;
    return {value:`${prefix}${amount[2]}`, note:note || 'Published salary · offer unconfirmed', lowerBound};
  }

  function summaryMetrics(job) {
    const facts = node('dl', 'js-summary-metrics');
    facts.setAttribute('aria-label', 'Key job metrics');
    jobMetrics(job).forEach(([label, value, note, , lowRating]) => {
      const item = node('div');
      item.append(node('dt', '', label), node('dd', lowRating ? 'js-rating-low' : '', value), node('dd', 'js-summary-metric-note', note));
      facts.append(item);
    });
    return facts;
  }

  function detailMetrics(job) {
    const strip = node('div', 'js-detail-metrics');
    strip.setAttribute('aria-label', 'Key job metrics');
    jobMetrics(job).forEach(([label, value, note, target, lowRating]) => {
      const control = node('button', 'js-metric');
      control.type = 'button';
      control.dataset.expand = `job-${target}`;
      control.setAttribute('aria-label', `${label}: ${value}. ${note}. Show supporting details`);
      control.append(node('span', 'js-metric-label', label), node('strong', lowRating ? 'js-metric-value js-rating-low' : 'js-metric-value', value), node('span', 'js-metric-note', note));
      const cue = node('span', 'js-metric-cue', 'View details ↘'); cue.setAttribute('aria-hidden', 'true'); control.append(cue);
      strip.append(control);
    });
    return strip;
  }

  function detailOverview(job) {
    const section = node('section', 'js-detail-overview');
    const position = node('div');
    position.append(node('h2', '', 'The position'), node('p', '', overview(job).description));
    const company = node('div');
    company.append(node('h2', '', 'The company'), node('p', '', text(job.company?.description, 'Company description not yet saved.')));
    const facts = node('p', 'js-overview-caption', overview(job).companySize);
    const website = link('Company website ↗', job.company?.website);
    if (website) facts.append(document.createTextNode(' · '), website);
    company.append(facts);
    const fit = node('div', 'js-fit-summary');
    fit.append(node('h2', '', 'Your fit'));
    if (job.highlight) fit.append(node('p', 'js-fit-highlight', job.highlight));
    fit.append(node('p', '', text(job.assessments?.qualifications, 'Candidate fit has not yet been assessed.')));
    section.append(position, company);
    appendOptional(section, explorationNote(job));
    section.append(fit);
    return section;
  }

  function explorationNote(job) {
    if (registerOf(job) !== 'other') return null;
    const note = node('div', 'js-exploration-note');
    note.append(node('strong', '', 'Why consider it'), node('p', '', text(job.explorationReason, 'An adjacent opportunity to explore; confirm the transfer requirements.')));
    return note;
  }

  function jobActions(job) {
    const actions = node('div', 'js-job-actions');
    actions.setAttribute('role', 'group');
    actions.setAttribute('aria-label', `Actions for ${text(job.title)} at ${text(job.employer)}`);
    actions.append(starButton(job));
    appendOptional(actions, link('View posting ↗', job.sourceUrl || job.applicationUrl, 'js-button js-button-secondary'));
    const workspace = state.applicationWorkspace;
    if (workspace?.projectId && workspace?.path) {
      const url = new URL('codex://threads/new');
      url.searchParams.set('projectId', workspace.projectId);
      url.searchParams.set('path', workspace.path);
      const locationHint = workspace.serverWorkspace ? `Use the live Job Search project on ${workspace.serverWorkspace}. Follow its AGENTS.md and use its saved register and files for this work. ` : '';
      url.searchParams.set('prompt', `${locationHint}Help me iterate on my résumé and cover letter for ${text(job.title)} at ${text(job.employer)}${job.requisition ? ` (requisition ${text(job.requisition)})` : ''}. Read the saved JS register role ${text(job.id)} and its evidence in this Job Search project. Posting: ${safeUrl(job.sourceUrl || job.applicationUrl)}. ${state.settings?.applicationGuidance || "Use my saved résumé and preserve candidate edits and factual limits."} Start with the fit and consequential gaps, preserve my edits, and ask useful questions before drafting.`);
      const handoff = node('a', 'js-button', 'Work on application');
      handoff.href = url.href;
      handoff.title = 'Open a prepared conversation in the Job Search project in Codex';
      actions.append(handoff);
    }
    if (!workspace?.projectId) {
      const handoff = node('button', 'js-button', 'Work on application');
      handoff.type = 'button';
      handoff.addEventListener('click', () => window.JobProfile.application(job));
      actions.append(handoff);
    }
    if (job.status === 'applied') actions.append(button('Undo applied', 'recommended', job));
    else if (job.status === 'recommended') actions.append(button('Applied', 'applied', job));
    if (job.status === 'dismissed') actions.append(button('Restore', job.restoreStatus || 'recommended', job));
    else actions.append(button('Archive', 'dismissed', job));
    return actions;
  }

  function fullPosting(job) {
    const section = node('section', 'js-full-posting');
    section.append(node('p', 'js-eyebrow', 'EMPLOYER’S DESCRIPTION'), node('h2', '', 'Full job posting'));
    const content = node('div', 'js-posting-content');
    section.append(content);
    const show = (posting) => {
      if (!content.isConnected) return;
      content.replaceChildren();
      if (!posting?.text) {
        content.append(node('p', 'js-posting-unavailable', text(posting?.note, 'Full employer text has not been saved for this role. Read the original posting for the complete description.')));
        appendOptional(content, link('Read the full employer posting ↗', job.sourceUrl || job.applicationUrl));
        return;
      }
      content.append(node('p', 'js-posting-provenance', `Employer text captured ${formatDate(posting.capturedOn)} · saved copy; the live posting may change.`));
      const body = node('div', 'js-posting-text');
      // Employer content is plain text, never executable markup.
      posting.text.split(/\n\s*\n/).filter(Boolean).forEach((paragraph) => {
        const heading = paragraph.length < 100 && !paragraph.includes('\n') && (/[:：]$/.test(paragraph) || /^[A-Z][A-Z\s&,/()–—-]{2,}$/.test(paragraph) || /^(what (you|we)|the (role|position)|about (us|the)|responsibilities|requirements|qualifications|benefits|compensation|position summary|job description|salary)/i.test(paragraph));
        body.append(node(heading ? 'h3' : 'p', paragraph.startsWith('• ') ? 'js-posting-bullet' : '', paragraph));
      });
      content.append(body);
    };
    content.append(node('p', 'js-posting-provenance', 'Loading the saved employer description…'));
    const cacheKey = `${job.id}:${text(job.sourceUrl || job.applicationUrl)}`;
    if (!postingCache.has(cacheKey)) postingCache.set(cacheKey, api(`/api/js/posting/${encodeURIComponent(job.id)}`).catch(() => null));
    postingCache.get(cacheKey).then(show);
    return section;
  }

  function supportingDetails(job) {
    const section = node('section', 'js-supporting-details');
    section.append(node('h2', '', 'Details & evidence'), node('p', 'js-supporting-intro', 'Expand an item to see the assessment, assumptions, calculations, and sources.'));
    const assessments = job.assessments || {};
    const commute = node('div');
    const breakdown = node('dl', 'js-commute-breakdown');
    let destination = '';
    try { destination = new URL(safeUrl(job.mapsUrl)).searchParams.get('destination') || ''; } catch { /* No saved directions route. */ }
    const route = commuteMetric(job);
    const items = [['One-way estimate', route.value], ['Evidence basis', route.note]];
    if (destination) items.push(['Destination used', destination]);
    if (/\b0?8:30\b/.test(text(assessments.commute))) items.push(['Sample arrival', '8:30 AM · see the dated route record below']);
    items.forEach(([label, value]) => { const row = node('div'); row.append(node('dt', '', label), node('dd', '', value)); breakdown.append(row); });
    commute.append(breakdown, node('h3', '', 'Route basis'), node('p', '', text(assessments.commute, 'Commute not yet assessed.')),
      node('h3', '', 'Attendance & travel'), node('p', '', text(assessments.attendance, 'Attendance not established.')));
    appendOptional(commute, link('Open route in Google Maps ↗', job.mapsUrl));
    const pay = node('div'); pay.append(node('p', '', text(assessments.pay, 'Base pay not yet established.')));
    const company = node('div'); company.append(companyFacts(job));
    appendOptional(company, link('Employee reviews ↗', job.reviewUrl || job.rating?.url));
    if (job.company?.sector) company.append(node('p', '', `Sector: ${text(job.company.sector)}`));
    if (job.company?.asOf) company.append(node('p', 'js-detail-source-date', `Company facts as of ${text(job.company.asOf)} · checked ${formatDate(job.company.checkedOn)}`));
    const fit = node('div');
    [['Interesting work', assessments.work], ['People & culture', assessments.people], ['Eligibility', assessments.eligibility]].forEach(([label, value]) => fit.append(node('h3', '', label), node('p', '', text(value, 'Not yet assessed.'))));
    fit.append(node('h3', '', 'Employer-listed qualifications'), qualificationList(overview(job).qualifications));
    appendOptional(fit, decisionNote(job));
    const sources = node('div');
    sources.append(node('p', '', text(job.postingStatus, 'Posting status unknown.')), evidenceDetails(job).lastChild, sourceLinks(job));
    section.append(
      disclosure(job, 'commute', 'Commute, attendance & travel', `${route.value} · ${route.note}`, commute),
      disclosure(job, 'pay', 'Pay & compensation', basePayMetric(overview(job).basePay).value === 'Unconfirmed' ? 'Base pay unconfirmed' : overview(job).basePay, pay),
      disclosure(job, 'company', 'Company & employee reviews', ratingText(`${text(job.size?.label, 'Size unknown')} · ${text(job.rating?.display, 'Rating unavailable')}`), company),
      disclosure(job, 'resilience', 'AI & job resilience', `AI resilience ${aiMetric(job).display} · overall index ${text(job.resilience?.score?.display, 'not assessed')}`, resilienceDetails(job)),
      disclosure(job, 'fit', 'Fit, people & eligibility', 'Work, team evidence, qualifications, and questions to resolve', fit),
      disclosure(job, 'sources', 'Posting status & sources', `${(job.evidence || []).length} saved sources · role checked ${formatDate(job.checkedOn)}`, sources));
    const documents = downloads(job);
    const status = generationStatus(job);
    if (documents || status) section.append(disclosure(job, 'application-tools', 'Application documents', '', documents, status));
    return section;
  }

  function jobCard(job, latest) {
    const card = node('article', 'js-job-card');
    card.dataset.job = text(job.id);
    card.dataset.latest = String(latest);
    const header = node('header', 'js-card-header');
    const topline = node('div', 'js-card-topline');
    if (latest) topline.append(node('span', 'js-latest-badge', 'Latest recommendation'));
    const meta = node('div', 'js-card-meta');
    if (job.requisition) meta.append(node('span', '', `Req. ${text(job.requisition)}`));
    meta.append(node('span', '', `Role checked ${formatDate(job.checkedOn)}`), jobActions(job));
    if (topline.childElementCount) header.append(topline);
    header.append(roleHeading(job, 'h1'), meta);
    if (job.status === 'dismissed') header.append(node('p', 'js-applied-label', 'Archived'));
    if (job.status === 'applied') header.append(node('p', 'js-applied-label', `Applied · ${formatDate(job.appliedOn, 'date unknown')}`));
    card.append(header, detailMetrics(job), detailOverview(job), fullPosting(job), supportingDetails(job));
    const footer = node('div', 'js-card-footer');
    footer.append(node('p', 'js-card-checked', `Recommended ${formatDate(job.recommendedOn)} · Role checked ${formatDate(job.checkedOn)}`));
    card.append(footer);
    return card;
  }

  function selectedJobId() {
    if (!window.location.hash.startsWith('#job/')) return null;
    try { return decodeURIComponent(window.location.hash.slice(5)); } catch { return ''; }
  }

  function renderTabs() {
    for (const name of tabs) {
      const tab = $(tabId(name));
      tab.setAttribute('aria-selected', String(name === activeTab));
      tab.tabIndex = name === activeTab ? 0 : -1;
    }
    const showingMap = activeTab === 'map';
    const browse = $('browse-view');
    const brief = $('search-brief');
    const tabBar = $(tabId('map')).parentElement;
    if (showingMap && brief.previousElementSibling !== elements.mapPanel) elements.mapPanel.after(brief);
    if (!showingMap && brief.nextElementSibling !== tabBar) tabBar.before(brief);
    browse.classList.toggle('js-map-browse', showingMap);
    $('register-description').hidden = showingMap;
    $('register-panel').hidden = showingMap;
    $('register-panel').setAttribute('aria-labelledby', tabId(activeRegister));
    elements.mapPanel.hidden = !showingMap;
  }

  function loadMapStyles() {
    return new Promise((resolve, reject) => {
      const style = node('link');
      style.rel = 'stylesheet';
      style.href = '/js/position-map.css';
      style.onload = resolve;
      style.onerror = reject;
      document.head.append(style);
    });
  }

  function renderMap() {
    if (!state || activeTab !== 'map' || selectedJobId() !== null) return;
    if (positionMapLoad?.ready) {
      elements.mapRefresh.hidden = true;
      window.jsPositionMap.render(elements.positionMap,
        state.jobs.filter((job) => ['recommended', 'applied'].includes(job.status)), positionMapLoad.home, commuteMetric, state.settings?.mapView);
      elements.positionMap.setAttribute('aria-busy', 'false');
    } else if (!positionMapLoad) {
      positionMapLoad = {ready:false, home:null};
      elements.mapRefresh.hidden = true;
      elements.positionMap.setAttribute('aria-busy', 'true');
      api('/api/js/map-home').then(({home}) => {
        positionMapLoad.home = home;
        if (positionMapLoad.ready) renderMap();
      }).catch(() => {});
      Promise.all([
        import('/js/map-places.js'), import('/js/map-locations.js'),
        import('/js/position-map-basemap.js'), import('/js/position-map-roads.js').catch(() => null),
        import('/js/position-map-regional-roads.js').catch(() => null),
        import('/js/position-map.js'), loadMapStyles(),
      ]).then(() => {
        if (!window.jsPositionMap?.render) throw new Error('Position map did not load.');
        positionMapLoad.ready = true;
        renderMap();
      }).catch(() => {
        positionMapLoad.ready = false;
        elements.mapRefresh.hidden = true;
        elements.positionMap.replaceChildren(emptyState('Position map unavailable', 'Reload the page to try again. The two registers are still available.'));
        elements.positionMap.setAttribute('aria-busy', 'false');
      });
    }
  }

  function mapReturnTarget(id) {
    if (lastMapEntry?.dataset.mapJobId === id && lastMapEntry.getClientRects().length) return lastMapEntry;
    return [...elements.positionMap.querySelectorAll('[data-map-job-id]')]
      .find((item) => item.dataset.mapJobId === id && item.getClientRects().length) || $(tabId('map'));
  }

  function renderRoute(navigate = false) {
    if (!state) return;
    const id = selectedJobId();
    const detail = id !== null;
    const entering = detail && activeDetailId === null;
    const leaving = !detail && activeDetailId !== null;
    if (entering) browseScroll = window.scrollY;
    $('browse-view').hidden = detail;
    $('detail-view').hidden = !detail;
    if (detail) {
      const job = state.jobs.find((item) => item.id === id);
      const signature = JSON.stringify([job, Boolean(mutations.size)]);
      if (signature !== detailSignature) {
        $('detail-content').replaceChildren(job ? jobCard(job, false) : emptyState('Role not found', 'Return to the shortlist to choose a saved job.'));
        detailSignature = signature;
      }
      $('detail-position').textContent = job ? job.employer : '';
      $('back-to-list').textContent = activeTab === 'map' ? '← Back to Map' : activeRegister === 'other' ? '← Back to Other Positions' : '← Back to recommendations';
      $('back-to-list').href = tabHashes[activeTab];
      document.title = job ? `${job.title} · ${job.employer} · Job Hub` : 'Job details · Job Hub';
      if (navigate || entering) {
        window.scrollTo({top: 0, behavior: 'instant'});
        $('detail-content').querySelector('h1')?.focus({preventScroll:true});
      }
    } else {
      document.title = activeTab === 'map' ? 'Position map · Job Hub' : 'Job Hub';
      renderMap();
      if (leaving && !['#applied-register', '#archived-register'].includes(window.location.hash)) {
        window.scrollTo({top:browseScroll, behavior:'instant'});
        const previous = activeTab === 'map' ? mapReturnTarget(activeDetailId)
          : [...document.querySelectorAll('.js-summary-open')].find((item) => item.dataset.id === activeDetailId);
        previous?.focus({preventScroll:true});
      }
    }
    activeDetailId = id;
  }

  function emptyState(title, message) {
    const empty = node('div', 'js-empty');
    empty.append(node('h3', '', title), node('p', '', message));
    return empty;
  }

  function reconcile(container, children) {
    children.forEach((child, index) => {
      if (container.children[index] !== child) container.insertBefore(child, container.children[index] || null);
    });
    while (container.children.length > children.length) container.lastElementChild.remove();
  }

  const metricOrders = {
    distance: {description:'Shortest one-way drive first', value:routeMiles},
    pay: {description:'Highest published base range minimum first', value:job => basePayMetric(overview(job).basePay).lowerBound},
    rating: {description:'Highest employee rating first', value:job => {
      const score = overview(job).employeeRating.match(employeeScore);
      return score ? Number(score[1]) : null;
    }},
  };

  function sortByMetric(jobs, order) {
    const values = new Map(jobs.map(job => [job, metricOrders[order].value(job)]));
    jobs.sort((a, b) => {
      const left = values.get(a), right = values.get(b);
      if (left == null || right == null) return Number(left == null) - Number(right == null);
      return order === 'distance' ? left - right : right - left;
    });
  }

  function render() {
    renderTabs();
    if (!state) return;
    const focused = document.activeElement;
    const focusIntent = pendingFocus && (focused === document.body || !focused?.isConnected || focused?.dataset?.focus === pendingFocus.key) ? pendingFocus : null;
    if (pendingFocus && !focusIntent && !mutations.size) pendingFocus = null;
    const focusKey = focusIntent?.key || focused?.dataset?.focus;
    const focusJob = focusIntent?.job || focused?.dataset?.id;
    const expanded = new Set([...document.querySelectorAll('details[data-detail][open]')].map((item) => item.dataset.detail));
    renderFreshness();
    const inRegister = (job) => registerOf(job) === activeRegister;
    const recommended = state.jobs.filter((job) => job.status === 'recommended' && inRegister(job)).sort((a, b) => dateKey(b.recommendedOn) - dateKey(a.recommendedOn) || dateKey(b.checkedOn) - dateKey(a.checkedOn));
    const applied = state.jobs.filter((job) => job.status === 'applied' && inRegister(job)).sort((a, b) => dateKey(b.appliedOn) - dateKey(a.appliedOn));
    const archived = state.jobs.filter((job) => job.status === 'dismissed' && inRegister(job));
    ['main', 'other'].forEach((register) => {
      $(`${register}-positions-count`).textContent = String(state.jobs.filter((job) => job.status === 'recommended' && registerOf(job) === register).length);
    });
    $('register-description').textContent = activeRegister === 'other' ? 'Design, adjacent fields, and unusual opportunities. The same practical assessments, with a broader view of the work.' : 'Roles aligned with your saved search interests.';
    $('recommended-title').textContent = activeRegister === 'other' ? 'Other Positions' : 'Recommendations';
    const latestIds = new Set(recommended.slice(0, 2).map((job) => text(job.id)));
    if (elements.order.value === 'resilience') recommended.sort((a, b) => {
      const left = a.resilience?.score, right = b.resilience?.score;
      return (right?.assessedFactors ? right.low : -1) - (left?.assessedFactors ? left.low : -1);
    });
    const order = elements.order.value;
    if (metricOrders[order]) {
      for (const jobs of [recommended, applied, archived]) sortByMetric(jobs, order);
    } else {
      for (const jobs of [recommended, applied, archived]) jobs.sort((a, b) => Number(Boolean(b.starred)) - Number(Boolean(a.starred)));
    }
    const visibleRecommended = recommended.filter(matches);
    const visibleApplied = applied.filter(matches);
    const visibleArchived = archived.filter(matches);
    $('archived-count').textContent = $('archived-heading-count').textContent = String(archived.length);
    $('recommended-count').textContent = String(recommended.length);
    $('applied-count').textContent = String(applied.length);
    $('applied-heading-count').textContent = String(applied.length);
    const filtering = Boolean(elements.search.value.trim()) || elements.posting.value !== 'all';
    const starredCount = state.jobs.filter((job) => job.starred && inRegister(job)).length;
    const summary = filtering
      ? `${visibleRecommended.length} of ${recommended.length} recommendations · ${visibleApplied.length} of ${applied.length} applied · ${visibleArchived.length} of ${archived.length} archived`
      : `${recommended.length} recommendations · ${applied.length} applied · ${archived.length} archived`;
    const orderNote = metricOrders[order] ? `${metricOrders[order].description} · unknowns last` : starredCount ? `${starredCount} starred · stars first` : '';
    $('filter-summary').textContent = [summary, orderNote].filter(Boolean).join(' · ');
    const usedKeys = new Set();
    const cards = (jobs, type) => jobs.map((job) => {
      const key = `${type}:${job.id}`;
      usedKeys.add(key);
      const latest = latestIds.has(text(job.id));
      const signature = JSON.stringify([job, latest, Boolean(mutations.size)]);
      let cached = cardCache.get(key);
      if (!cached || cached.signature !== signature) {
        cached = { signature, element: summaryCard(job, latest) };
        cardCache.set(key, cached);
      }
      return cached.element;
    });
    const recommendedCards = cards(visibleRecommended, 'recommended');
    const appliedCards = cards(visibleApplied, 'applied');
    reconcile(elements.recommended, recommendedCards.length ? recommendedCards : [emptyState(filtering ? 'No recommendations match' : activeRegister === 'other' ? 'Room for something unexpected' : 'Your next recommendations will appear here', filtering ? 'Try another search or posting filter.' : activeRegister === 'other' ? 'Run search to look for design work, adjacent fields, and creative opportunities alongside your main search.' : 'Run search to find new roles using your current interests and stars.')]);
    reconcile(elements.applied, appliedCards.length ? appliedCards : [emptyState(filtering ? 'No applications match' : 'No applications recorded yet', filtering ? 'Try another search or posting filter.' : 'Use Applied on a recommendation to move it into this register.')]);
    const archivedCards = cards(visibleArchived, 'dismissed');
    reconcile(elements.archived, archivedCards.length ? archivedCards : [emptyState(filtering ? 'No archived jobs match' : 'No archived jobs', filtering ? 'Try another search or posting filter.' : 'Jobs you archive appear here and can be restored.')]);
    for (const key of cardCache.keys()) if (!usedKeys.has(key)) cardCache.delete(key);
    renderRoute();
    document.querySelectorAll('details[data-detail]').forEach((item) => { if (expanded.has(item.dataset.detail)) item.open = true; });
    elements.recommended.setAttribute('aria-busy', 'false');
    if (focusKey && (!focused.isConnected || focusIntent) && !mutations.size) {
      const controls = [...document.querySelectorAll('[data-focus]')].filter((item) => item.getClientRects().length);
      const replacement = controls.find((item) => item.dataset.focus === focusKey) || controls.find((item) => item.dataset.id === focusJob && ['recommended', 'applied'].includes(item.dataset.action)) || focusIntent?.fallback;
      if (replacement && !replacement.disabled) replacement.focus({ preventScroll: Boolean(focusIntent?.fallback) || replacement.dataset.focus === focusKey });
      pendingFocus = null;
    }
  }

  function acceptState(next) {
    if (!next || !Array.isArray(next.jobs)) throw new Error('The job search returned an unreadable response.');
    const activeBefore = previousActiveGeneration;
    const activeNow = new Map();
    next.jobs.forEach((job) => generations(job).forEach((item) => {
      const key = `${job.id}:${item.id || item.kind}`;
      if (isActive(item)) activeNow.set(key, true);
      else if (activeBefore.has(key)) {
        const label = item.kind === 'cover-letter' ? 'Cover letter' : 'Resume';
        notify(`${label} for ${text(job.employer, 'the selected role')}: ${text(item.status)}. ${text(item.error || item.message)}`.trim(), ['failed', 'interrupted'].includes(item.status) ? 'error' : 'success');
      }
    }));
    previousActiveGeneration = activeNow;
    state = next;
    window.dispatchEvent(new CustomEvent("jobhub:state", {detail:next}));
    const selected = state.jobs.find((job) => job.id === selectedJobId());
    if (selected && activeTab !== 'map') activeTab = activeRegister = registerOf(selected);
    render();
  }

  async function api(path, options = {}) {
    const controller = new AbortController();
    const timeout = window.setTimeout(() => controller.abort(), 20000);
    try {
      const response = await fetch(path, { cache: 'no-store', credentials: 'same-origin', ...options, signal: controller.signal, headers: { Accept: 'application/json', ...(options.body ? { 'Content-Type': 'application/json' } : {}), ...options.headers } });
      let data;
      try { data = await response.json(); } catch { throw new Error('The job search service did not return readable data.'); }
      if (!response.ok) {
        const error = new Error(text(data.error?.message || data.error || data.message, `Request failed (${response.status}).`));
        error.status = response.status;
        throw error;
      }
      return data;
    } catch (error) {
      if (error.name === 'AbortError') throw new Error('The job search service took too long to respond. Refresh the view to try again.');
      throw error;
    } finally { window.clearTimeout(timeout); }
  }

  function schedulePoll() {
    window.clearTimeout(pollTimer);
    if (!disposed) pollTimer = window.setTimeout(() => refresh(false), hasGeneration() || hasSearch() ? 2500 : 60000);
  }

  async function runSearch() {
    if (elements.runSearch.disabled || hasSearch()) return;
    searchPending = true;
    renderFreshness();
    dataEpoch += 1;
    try {
      acceptState(await api('/api/js/search', {method:'POST', body:'{}'}));
    } catch (error) {
      notify(`Unable to start the search. ${error.message}`, 'error');
    } finally {
      searchPending = false;
      renderFreshness();
      schedulePoll();
    }
  }

  function selectTab(tab, focus = false) {
    if (!tabs.includes(tab)) return;
    const enteringMap = tab === 'map' && activeTab !== 'map';
    if (activeTab !== 'map') registerScroll[activeRegister] = elements.recommended.scrollTop;
    activeTab = tab;
    if (tab !== 'map') activeRegister = tab;
    history.replaceState(null, '', tabHashes[tab]);
    render();
    if (enteringMap) window.scrollTo({top:0, behavior:'instant'});
    if (tab !== 'map') elements.recommended.scrollTop = registerScroll[tab];
    if (focus) $(tabId(tab)).focus({preventScroll:true});
  }

  async function refresh(manual = false) {
    if (requestInProgress || disposed || mutations.size) { schedulePoll(); return; }
    requestInProgress = true;
    const epoch = dataEpoch;
    elements.refresh.disabled = true;
    elements.mapRefresh.disabled = true;
    try {
      const next = await api('/api/js/state');
      if (epoch !== dataEpoch) return;
      acceptState(next);
      if (manual) notify('Saved jobs refreshed.');
      else if (loadFailed) notify('The connection to your saved search has been restored.');
      loadFailed = false;
    } catch (error) {
      loadFailed = true;
      notify(`Unable to refresh the search. ${error.message}${state ? ' Your last loaded recommendations remain visible.' : ''}`, 'error');
      if (!state) {
        elements.checked.textContent = 'Unable to load saved jobs';
        elements.feedDot.dataset.state = 'unknown';
        elements.summary.textContent = 'The saved recommendations could not be loaded. Use Refresh view to reconnect.';
        elements.recommended.replaceChildren(emptyState('Your search is temporarily unavailable', 'Refresh the view to try connecting again.'));
        elements.archived.replaceChildren(emptyState('Archive unavailable', 'Refresh the view to load archived jobs.'));
        elements.applied.replaceChildren(emptyState('Application register unavailable', 'Your application history will return when the connection is restored.'));
        elements.recommended.setAttribute('aria-busy', 'false');
        elements.positionMap.replaceChildren(emptyState('Your search is temporarily unavailable', 'Refresh the view to load saved role locations.'));
        elements.positionMap.setAttribute('aria-busy', 'false');
        elements.mapRefresh.hidden = false;
      }
    } finally {
      requestInProgress = false;
      elements.refresh.disabled = false;
      elements.mapRefresh.disabled = false;
      schedulePoll();
    }
  }

  async function mutate(control) {
    if (!state) return;
    const id = control.dataset.id;
    const job = state.jobs.find((item) => text(item.id) === id);
    if (!job || mutations.size) return;
    const action = control.dataset.action;
    const card = action === 'dismissed' && control.closest('article[data-job]');
    const neighbor = card && (card.nextElementSibling || card.previousElementSibling);
    const archiveList = card && card.parentElement;
    pendingFocus = { key: control.dataset.focus, job: id };
    dataEpoch += 1;
    mutations.add(id);
    render();
    try {
      const starring = action === 'star';
      const payload = starring ? {id:job.id, starred:!job.starred, revision:job.revision} : { id: job.id, status: action, revision: job.revision };
      const next = await api(starring ? '/api/js/star' : '/api/js/status', { method: 'POST', body: JSON.stringify(payload) });
      if (archiveList && pendingFocus) {
        // Keep keyboard users on the shortlist after removing the focused card.
        pendingFocus = {key:`${neighbor?.dataset.job}:dismissed:`, fallback:archiveList.closest('section')};
      }
      acceptState(next);
      if (starring) {
        if (!job.starred && !metricOrders[elements.order.value]) elements.recommended.scrollTop = 0;
        notify(job.starred ? `${job.employer} unstarred. Its description is no longer an active preference signal.` : `${job.employer} starred. Its job description will help guide future recommendations.`);
      } else if (action === 'dismissed') notify(`${job.employer} moved to Archived jobs. Use Restore to return it to ${job.status === 'applied' ? 'Applied' : 'recommendations'}.`);
      else if (job.status === 'dismissed') notify(`${job.employer} restored to ${action === 'applied' ? 'Applied' : 'recommendations'}.`);
      else if (action === 'applied') notify(`${text(job.employer, 'This role')} moved to the Applied register. You can undo that change there.`);
      else notify(`${text(job.employer, 'This role')} moved back to Recommendations.`);
    } catch (error) {
      if (error.status === 409) {
        try { acceptState(await api('/api/js/state')); } catch { /* The action error still explains the conflict. */ }
      }
      notify(error.message, 'error');
    } finally {
      mutations.delete(id);
      render();
      schedulePoll();
    }
  }

  window.addEventListener('jobhub:searchpending', (event) => { searchPending = Boolean(event.detail); if (state) renderFreshness(); });
  window.addEventListener('jobhub:updated', (event) => acceptState(event.detail));

  document.addEventListener('click', (event) => {
    const metric = event.target.closest('button[data-expand]');
    if (metric) {
      const details = $(metric.dataset.expand);
      if (details) {
        details.open = true;
        details.scrollIntoView({behavior:window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth', block:'start'});
        details.querySelector('summary')?.focus({preventScroll:true});
      }
      return;
    }
    const control = event.target.closest('button[data-action]');
    if (control && !control.disabled) mutate(control);
  });
  elements.search.addEventListener('input', () => { elements.recommended.scrollTop = 0; render(); });
  elements.posting.addEventListener('change', () => { elements.recommended.scrollTop = 0; render(); });
  elements.order.addEventListener('change', () => { elements.recommended.scrollTop = 0; render(); });
  elements.refresh.addEventListener('click', () => refresh(true));
  elements.mapRefresh.addEventListener('click', () => refresh(true));
  elements.runSearch.addEventListener('click', runSearch);
  elements.positionMap.addEventListener('click', (event) => {
    const entry = event.target.closest('a[data-map-job-id]');
    if (entry) lastMapEntry = entry;
  });
  document.querySelectorAll('[role="tab"][data-register]').forEach((tab) => {
    tab.addEventListener('click', () => selectTab(tab.dataset.register));
    tab.addEventListener('keydown', (event) => {
      if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) {
        event.preventDefault();
        const offset = event.key === 'ArrowLeft' ? -1 : 1;
        const index = tabs.indexOf(tab.dataset.register);
        selectTab(event.key === 'Home' ? tabs[0] : event.key === 'End' ? tabs.at(-1) : tabs[(index + offset + tabs.length) % tabs.length], true);
      }
    });
  });
  $('dismiss-notice').addEventListener('click', () => { elements.notice.hidden = true; });
  window.addEventListener('hashchange', (event) => {
    const hash = window.location.hash;
    if (selectedJobId() !== null) {
      const fromMap = new URL(event.oldURL).hash === tabHashes.map;
      if (fromMap) history.replaceState({...history.state, jsReturnToMap:true}, '');
      if (fromMap || history.state?.jsReturnToMap) activeTab = 'map';
      else {
        const selected = state?.jobs.find((job) => job.id === selectedJobId());
        if (selected) activeRegister = registerOf(selected);
        activeTab = activeRegister;
      }
    } else if (hash === tabHashes.map) activeTab = 'map';
    else if (hash === tabHashes.other) activeTab = activeRegister = 'other';
    else if (['', tabHashes.main].includes(hash)) activeTab = activeRegister = 'main';
    else if (['#applied-register', '#archived-register'].includes(hash)) activeTab = activeRegister;
    render();
    renderRoute(true);
    if (['#applied-register', '#archived-register'].includes(hash)) $(hash.slice(1)).scrollIntoView();
  });
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') refresh(false); });
  window.addEventListener('pagehide', () => { disposed = true; window.clearTimeout(pollTimer); });
  window.addEventListener('pageshow', () => { if (disposed) { disposed = false; refresh(false); } });
  renderTabs();
  refresh(false);
})();
