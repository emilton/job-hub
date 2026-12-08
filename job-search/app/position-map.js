(() => {
  'use strict';

  const instances = new WeakMap();
  const radians = Math.PI / 180;
  const mercatorLimit = 85;
  const minimumScale = 1.4;
  const maximumScale = 4000;
  const localBounds = [[-125, 25], [-66, 49]];
  const metroHubs = ['Chicago', 'Rockford', 'Aurora', 'Elgin', 'Naperville', 'Joliet',
    'Waukegan', 'St. Charles', 'Geneva', 'Batavia', 'West Chicago', 'Wheaton',
    'Schaumburg', 'Evanston', 'Arlington Heights', 'McHenry', 'Crystal Lake', 'Lake Forest',
    'Downers Grove', 'Bolingbrook', 'Oak Brook', 'Des Plaines', 'DeKalb', 'Woodstock'];
  const suburbs = ['Algonquin', 'Bartlett', 'Carol Stream', 'Elmhurst', 'Huntley', 'Highland Park',
    'Lake Zurich', 'Lisle', 'Lombard', 'Niles', 'Northbrook', 'North Aurora', 'Oak Park',
    'Oswego', 'Plainfield', 'Romeoville', 'Sandwich', 'Skokie', 'South Elgin', 'Sugar Grove',
    'Warrenville', 'Yorkville'];
  const regionalLabels = [
    ['Illinois', -89.25, 40.15], ['Wisconsin', -89.8, 44.55], ['Indiana', -86.08, 40.15],
    ['Michigan', -84.75, 44.45], ['Iowa', -93.48, 42.05], ['Ohio', -82.8, 40.35],
    ['Minnesota', -94.33, 46], ['Missouri', -92.5, 38.35], ['Kentucky', -85.6, 37.54],
    ['California', -119.75, 36.55], ['Nevada', -116.93, 39.22], ['Texas', -99.34, 31.3],
    ['Utah', -111.7, 39.5], ['Colorado', -105.5, 39], ['New York', -75, 43],
    ['Pennsylvania', -77.8, 40.9], ['Virginia', -78.7, 37.4], ['Ontario', -83.2, 47.2],
  ];
  const numberedRoute = /^(I|US|IL|WI|IN|IA|MI|MO)[- ]*(\d+[A-Z]?)$/i;

  function isNumberedRoute([name]) { return numberedRoute.test(name); }

  function isMajorFreeway(road) {
    const [name] = road;
    return isNumberedRoute(road)
      || /^(?:Tri-State Tollway|(?:Adlai )?Stevenson Expy|Eisenhower Expy)$/i.test(name);
  }

  const clamp = (n, min, max) => Math.min(max, Math.max(min, n));

  function project(lng, lat) {
    return [lng, -Math.asinh(Math.tan(clamp(lat, -mercatorLimit, mercatorLimit) * radians)) / radians];
  }

  function getMetroPlaces() {
    // The Census Gazetteer supplies representative points for cities, villages and smaller places.
    const gazetteer = window.JobMapPlaces || {};
    const priorities = new Map([...metroHubs, ...suburbs].map((name, order) => [name, order]));
    const places = [];
    for (const state of ['IL', 'IN', 'WI']) {
      for (const row of (gazetteer[state] || '').split('\n')) {
        const [name, latitude, longitude] = row.split('|');
        const lat = Number(latitude);
        const lng = Number(longitude);
        if (!(lat >= 40.8 && lat <= 42.85 && lng >= -89.7 && lng <= -86.95)) continue;
        const rank = state === 'IL' ? (priorities.get(name) ?? priorities.size) : priorities.size;
        const isCity = rank < metroHubs.length;
        const minScale = isCity ? 150 : rank < priorities.size ? 490 : 870;
        const overviewScale = isCity ? 150 : rank < priorities.size ? 960 : 1700;
        places.push({name, point: project(lng, lat), rank, minScale, overviewScale, isCity});
      }
    }
    return places.sort((a, b) => a.rank - b.rank || a.name.localeCompare(b.name));
  }

  function node(tag, className, content) {
    const item = document.createElement(tag);
    item.className = className;
    if (content !== undefined) item.textContent = content;
    return item;
  }

  function button(label, className, action) {
    const item = node('button', className, label);
    item.type = 'button';
    item.addEventListener('click', action);
    return item;
  }

  function markerIcon(applied) {
    const ns = 'http://www.w3.org/2000/svg';
    const icon = document.createElementNS(ns, 'svg');
    icon.setAttribute('viewBox', '0 0 24 24');
    icon.setAttribute('class', applied ? 'js-map-star-icon' : 'js-map-pin-icon');
    icon.setAttribute('aria-hidden', 'true');
    icon.setAttribute('focusable', 'false');
    const path = document.createElementNS(ns, 'path');
    path.setAttribute('d', applied
      ? 'M12 2.4l2.85 5.82 6.43.92-4.64 4.51 1.1 6.42L12 17.04l-5.74 3.03 1.1-6.42-4.64-4.51 6.43-.92z'
      : 'M12 21s7-6.16 7-12a7 7 0 1 0-14 0c0 5.84 7 12 7 12z');
    icon.append(path);
    if (!applied) {
      const center = document.createElementNS(ns, 'circle');
      center.setAttribute('cx', '12');
      center.setAttribute('cy', '9');
      center.setAttribute('r', '2.45');
      icon.append(center);
    }
    return icon;
  }

  function roleLink(job, className, content) {
    const item = node('a', className, content);
    item.href = '#job/' + encodeURIComponent(job.id);
    item.dataset.mapJobId = job.id;
    return item;
  }

  function placeLabel(point) {
    const notes = [];
    if (point.precision === 'city') notes.push('city center');
    if (point.option) notes.push('listed worksite option');
    return notes.length ? point.label + ' (' + notes.join(' · ') + ')' : point.label;
  }

  function svgNode(tag, attrs = {}, content) {
    const item = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [name, value] of Object.entries(attrs)) item.setAttribute(name, String(value));
    if (content !== undefined) item.textContent = content;
    return item;
  }

  function houseIcon(attrs = {}) {
    const icon = svgNode('svg', {viewBox:'0 0 24 24', 'aria-hidden':true, class:'js-map-house-icon', ...attrs});
    icon.append(svgNode('path', {d:'M3 11 12 3l9 8v10h-6v-6H9v6H3z'}));
    return icon;
  }

  function makeLayer(lines, className, closed) {
    const group = svgNode('g', {class: className});
    for (const line of lines || []) {
      const commands = [];
      for (let i = 0; i < line.length; i += 2) {
        const [x, y] = project(line[i], line[i + 1]);
        commands.push((i === 0 ? 'M' : 'L') + x.toFixed(4) + ' ' + y.toFixed(4));
      }
      if (closed) commands.push('Z');
      group.append(svgNode('path', {d: commands.join(''), 'vector-effect': 'non-scaling-stroke'}));
    }
    return group;
  }

  function overlaps(a, b) {
    return a[0] < b[2] && a[2] > b[0] && a[1] < b[3] && a[3] > b[1];
  }

  function roadLayer(lines, className) {
    const group = svgNode('g', {class: className});
    const tiles = new Map();
    for (const [name, line] of lines || []) {
      const key = Math.floor(line[0] * 10) + ':' + Math.floor(line[1] * 10);
      if (!tiles.has(key)) tiles.set(key, {bounds:[Infinity, Infinity, -Infinity, -Infinity], roads:[]});
      const tile = tiles.get(key);
      for (let i = 0; i < line.length; i += 2) {
        const x = line[i], y = line[i + 1];
        tile.bounds[0] = Math.min(tile.bounds[0], x);
        tile.bounds[1] = Math.min(tile.bounds[1], y);
        tile.bounds[2] = Math.max(tile.bounds[2], x);
        tile.bounds[3] = Math.max(tile.bounds[3], y);
      }
      tile.roads.push({name, line});
    }
    for (const tile of tiles.values()) {
      const [w, s, e, n] = tile.bounds;
      tile.bounds = [...project(w, n), ...project(e, s)];
    }
    let visibleKey = '';

    function show(view, enabled, includeLabels = true) {
      group.style.display = enabled ? '' : 'none';
      if (!enabled) return [];
      const visible = [...tiles].filter(([, tile]) => overlaps(tile.bounds, view));
      const nextKey = visible.map(([key]) => key).join(',');
      if (nextKey !== visibleKey) {
        visibleKey = nextKey;
        group.replaceChildren(...visible.map(([, tile]) => {
          if (!tile.path) {
            const commands = [];
            for (const road of tile.roads) {
              const points = [];
              for (let i = 0; i < road.line.length; i += 2) {
                const point = project(road.line[i], road.line[i + 1]);
                commands.push((i === 0 ? 'M' : 'L') + point[0].toFixed(5) + ' ' + point[1].toFixed(5));
                if (road.name) points.push(point);
              }
              if (road.name) road.points = points;
            }
            tile.path = svgNode('path', {d:commands.join(''), 'vector-effect':'non-scaling-stroke'});
          }
          return tile.path;
        }));
      }
      return includeLabels ? visible.flatMap(([, tile]) => tile.roads.filter(({points}) => points)) : [];
    }
    return {group, show};
  }

  function makeMap(panel, preferredView) {
    const configuredBounds = Array.isArray(preferredView?.bounds) && preferredView.bounds.length === 2
      && preferredView.bounds.every(point => Array.isArray(point) && point.length === 2 && point.every(Number.isFinite))
      ? preferredView.bounds : null;
    const filters = node('div', 'js-map-filters');
    filters.setAttribute('role', 'group');
    filters.setAttribute('aria-label', 'Filter map positions');
    const filterButtons = new Map();
    for (const [status, label] of [['all', 'All'], ['recommended', 'Recommended'], ['applied', 'Applied']]) {
      const item = button(label, 'js-map-filter', () => selectFilter(status));
      if (status !== 'all') item.prepend(markerIcon(status === 'applied'));
      item.setAttribute('aria-pressed', String(status === 'all'));
      filters.append(item);
      filterButtons.set(status, item);
    }
    const count = node('p', 'js-map-count');
    const viewport = node('div', 'js-map-viewport');
    const surface = svgNode('svg', {
      class: 'js-map-canvas', tabindex: 0, role: 'img',
      'aria-label': 'Position map. Drag or use the arrow keys to pan. Use plus and minus to zoom. The Home key recenters the map.',
    });
    const overlay = node('div', 'js-map-markers');
    const sidebar = node('section', 'js-map-sidebar');
    sidebar.id = 'js-map-positions';
    const sidebarHeading = node('h2', 'js-map-sidebar-title');
    sidebarHeading.id = 'js-map-positions-title';
    sidebarHeading.tabIndex = -1;
    sidebar.setAttribute('aria-labelledby', sidebarHeading.id);
    const sidebarHeader = node('div', 'js-map-sidebar-heading');
    const sidebarList = node('ul', 'js-map-roles');
    const sidebarEmpty = node('p', 'js-map-sidebar-empty');
    const preview = node('section', 'js-map-preview');
    preview.id = 'js-map-position-preview';
    preview.setAttribute('aria-labelledby', 'js-map-preview-title');
    preview.hidden = true;
    const unmapped = node('details', 'js-map-unmapped');
    const unmappedHeading = node('summary', 'js-map-unmapped-heading');
    const unmappedList = node('ul', 'js-map-roles');
    const notes = node('div', 'js-map-notes');
    const attribution = node('p', '');
    const dataLink = node('a', '', 'Natural Earth');
    dataLink.href = 'https://www.naturalearthdata.com/about/terms-of-use/';
    dataLink.target = '_blank';
    dataLink.rel = 'noopener noreferrer';
    attribution.append(document.createTextNode('Basemap: '), dataLink);
    const countyRoads = window.JobMapRoads;
    const regionalRoads = window.JobMapRegionalRoads;
    if (countyRoads || regionalRoads) {
      const roadLink = node('a', '', 'U.S. Census TIGER/Line');
      roadLink.href = 'https://www.census.gov/geographies/mapping-files/time-series/geo/tiger-line-file.html';
      roadLink.target = '_blank';
      roadLink.rel = 'noopener noreferrer';
      attribution.append(document.createTextNode(' · Roads: '), roadLink);
      if (regionalRoads?.supplementalSource) {
        const highwayLink = node('a', '', 'FHWA');
        highwayLink.href = regionalRoads.supplementalSource;
        highwayLink.target = '_blank';
        highwayLink.rel = 'noopener noreferrer';
        attribution.append(document.createTextNode(' and '), highwayLink);
      }
    }
    notes.append(node('p', '', 'Pins and stars may mark a city center when the worksite is uncertain.'), attribution);
    const layout = node('div', 'js-map-layout');

    const basemap = window.JobMapBasemap || {};
    const roads = makeLayer(basemap.roads, 'js-map-geography-roads', false);
    const roadCasing = roads.cloneNode(true);
    roadCasing.setAttribute('class', 'js-map-geography-road-casing');
    const fallbackRoads = svgNode('g');
    fallbackRoads.append(roadCasing, roads);
    const details = svgNode('g');
    const network = regionalRoads || countyRoads;
    const localRoads = roadLayer(countyRoads?.local, 'js-map-detail-streets');
    const collectors = roadLayer(regionalRoads ? countyRoads?.collectors : [],
      'js-map-detail-collectors js-map-context-collectors');
    const numberedArterials = (network?.arterials || []).filter(isNumberedRoute);
    const namedArterials = (network?.arterials || []).filter((road) => !isNumberedRoute(road));
    const majorFreeways = (network?.expressways || []).filter(isMajorFreeway);
    const otherFreeways = (network?.expressways || []).filter((road) => !isMajorFreeway(road));
    // Route names change between TIGER records along the same corridor. Keep
    // the unnumbered sections visible as context so those changes do not cut
    // a road in two. Use a stronger stroke for identified highways.
    const contextRoads = roadLayer([...namedArterials, ...otherFreeways],
      'js-map-detail-arterials js-map-context-roads');
    const mainRoutes = roadLayer(numberedArterials, 'js-map-overview-routes');
    const expressways = roadLayer(majorFreeways, 'js-map-detail-expressways');
    if (regionalRoads?.bounds) {
      // The regional network covers the whole extent. The county collection
      // adds detail within an irregular footprint and cannot replace the basemap.
      const [w, s, e, n] = regionalRoads.bounds;
      const [x1, y1] = project(w, n), [x2, y2] = project(e, s);
      const clip = svgNode('clipPath', {id:'js-map-regional-road-clip'});
      clip.append(svgNode('path', {d:`M-180 -180H180V180H-180Z M${x1} ${y1}H${x2}V${y2}H${x1}Z`, 'clip-rule':'evenodd'}));
      const defs = svgNode('defs');
      defs.append(clip);
      surface.append(defs);
      fallbackRoads.setAttribute('clip-path', 'url(#js-map-regional-road-clip)');
    }
    details.append(makeLayer(basemap.rivers, 'js-map-geography-rivers', false), fallbackRoads,
      localRoads.group, collectors.group, contextRoads.group, mainRoutes.group, expressways.group);
    const geography = svgNode('g', {'aria-hidden': true});
    geography.append(
      makeLayer(basemap.land, 'js-map-geography-land', true),
      makeLayer(basemap.states, 'js-map-geography-states', true),
      makeLayer(basemap.lakes, 'js-map-geography-lakes', true),
      details,
    );
    const labels = svgNode('g', {class: 'js-map-labels', 'aria-hidden': true});
    const roadLabels = svgNode('g', {class:'js-map-road-labels', 'aria-hidden':true});
    const scaleBar = svgNode('g', {class: 'js-map-scale', 'aria-hidden': true});
    const homeOverlay = svgNode('svg', {class:'js-map-home-overlay', 'aria-hidden':true});
    const homeMarker = svgNode('g', {class:'js-map-home-marker', 'aria-hidden':true, hidden:''});
    const homeTitle = svgNode('title', {}, 'Home');
    const homeLabel = svgNode('text', {}, 'Home');
    homeMarker.append(homeTitle, svgNode('circle', {r:12}), houseIcon({x:-7, y:-7, width:14, height:14}), homeLabel);
    homeOverlay.append(homeMarker);
    surface.append(geography, roadLabels, labels, scaleBar);
    const places = getMetroPlaces();
    const regions = regionalLabels.map(([name, lng, lat]) => ({name, point: project(lng, lat)}));
    const lake = {name: 'Lake Michigan', point: project(-87.28, 42.22)};
    const textMetrics = document.createElement('canvas').getContext('2d');
    const labelWidths = new Map();

    let positions = [];
    let mapped = [];
    let statusFilter = 'all';
    let showDetail = false;
    let home = null;
    let homeSignature = '';
    let selection = null;
    let previewTrigger = null;
    let previewEntries = [];
    let previewJob = null;
    let sidebarEntries = [];
    let commuteFor = () => ({value:'Unconfirmed', note:''});
    let signature = '';
    let width = 0;
    let height = 0;
    let scale = 1;
    let preset = configuredBounds ? 'local' : 'all';
    let center = [0, 0];
    let frame = 0;
    const markers = new Map();
    const sidebarRows = new Map();
    const pointers = new Map();

    function screen(x, y) {
      return [(x - center[0]) * scale + width / 2, (y - center[1]) * scale + height / 2];
    }

    function mapControlBoxes() {
      return [[width - 55, 5, width, 175], [width - 188, height - 43, width, height], [0, height - 42, 110, height]];
    }

    function markerBoxes(groups) {
      return groups.map((group) => {
        const {markerX = group.x, markerY = group.y, markerHalfWidth = 22} = group;
        return [markerX - markerHalfWidth - 3, markerY - 22, markerX + markerHalfWidth + 3, markerY + 22];
      });
    }

    function drawHome(groups) {
      const [x, y] = home ? screen(...home) : [-1, -1];
      const onMap = x >= 0 && x <= width && y >= 0 && y <= height;
      homeMarker.toggleAttribute('hidden', !onMap);
      if (!onMap) return [];

      homeMarker.setAttribute('transform', `translate(${x} ${y})`);
      const busy = [...markerBoxes(groups), ...mapControlBoxes()];
      const iconBox = [x - 15, y - 15, x + 15, y + 15];
      const shifts = [[0, 25], [0, -19], [34, 4], [-34, 4], [0, 47], [0, -33]];
      for (const [dx, dy] of shifts) {
        const labelBox = [x + dx - 20, y + dy - 12, x + dx + 20, y + dy + 3];
        if (labelBox[0] < 3 || labelBox[1] < 3 || labelBox[2] > width - 3 || labelBox[3] > height - 3
          || busy.some((other) => overlaps(other, labelBox))) continue;
        homeLabel.removeAttribute('hidden');
        homeLabel.setAttribute('x', dx);
        homeLabel.setAttribute('y', dy);
        return [iconBox, labelBox];
      }
      homeLabel.setAttribute('hidden', '');
      return [iconBox];
    }

    function labelWidth(name, font) {
      const key = font + '\n' + name;
      if (!labelWidths.has(key)) {
        if (textMetrics) textMetrics.font = font + ' system-ui, sans-serif';
        labelWidths.set(key, Math.ceil(textMetrics?.measureText(name).width ?? name.length * 8));
      }
      return labelWidths.get(key);
    }

    function drawLabels(groups, extraOccupied = []) {
      const featureBoxes = [...markerBoxes(groups), ...extraOccupied];
      const occupied = [...featureBoxes, ...mapControlBoxes()];
      const regional = scale < 150;
      const items = [];
      const list = regional ? regions : [...places.filter((place) => scale >= (showDetail ? place.minScale : place.overviewScale)), lake];
      const placeLimit = showDetail || regional ? Infinity : clamp(Math.floor(width * height / 45000), 4, 12);
      let placeCount = 0;

      for (const place of list) {
        const isLake = place === lake;
        if (!isLake && placeCount >= placeLimit) continue;
        const {name, point, isCity} = place;
        const [x, y] = screen(...point);
        if (x < 3 || y < 3 || x > width - 3 || y > height - 3) continue;
        const length = labelWidth(name, isLake ? 'italic 600 14px' : isCity ? '700 13px' : regional ? '600 13px' : '600 12px');
        const marker = featureBoxes.find(([left, top, right, bottom]) => x >= left && x <= right && y >= top && y <= bottom);
        const [left, top, right, bottom] = marker || [x, y, x, y];
        const middle = x - length / 2;
        const sides = [[right + 7, y], [left - length - 7, y]];
        const stacked = [[middle, bottom + 13], [middle, top - 13]];
        const offsets = [[right + 5, bottom + 9], [left - length - 5, bottom + 9],
          [right + 5, top - 9], [left - length - 5, top - 9]];
        const candidates = isLake ? [[middle, y]] : [
          ...(marker ? [...stacked, ...sides] : [...sides, ...stacked]), ...offsets,
        ];
        for (const [labelX, labelY] of candidates) {
          const box = [labelX - 4, labelY - 9, labelX + length + 4, labelY + 9];
          if (box[0] < 4 || box[1] < 4 || box[2] > width - 4 || box[3] > height - 4
            || occupied.some(([a, b, c, d]) => a < box[2] && b < box[3] && c > box[0] && d > box[1])) continue;
          const labelClass = isLake ? 'js-map-lake-label' : regional ? 'js-map-region-label'
            : isCity ? 'js-map-city-label' : 'js-map-town-label';
          if (!regional && !isLake && !marker) {
            items.push(svgNode('circle', {cx: x, cy: y, r: 2, class: 'js-map-place-dot'}));
          }
          items.push(svgNode('text', {x: isLake ? x : labelX, y: labelY, class: labelClass}, name));
          occupied.push(box);
          if (!isLake) placeCount++;
          break;
        }
      }
      labels.replaceChildren(...items);
      return occupied;
    }

    function drawScale() {
      const milesPerPixel = 69.17 / Math.cosh(center[1] * radians) / scale;
      const unit = (width < 420 ? 60 : 90) * milesPerPixel;
      const power = 10 ** Math.floor(Math.log10(unit));
      const scaleMiles = (unit >= 5 * power ? 5 : unit >= 2 * power ? 2 : 1) * power;
      const length = scaleMiles / milesPerPixel;
      const bottom = height - 13;
      scaleBar.replaceChildren(
        svgNode('rect', {x: 8, y: bottom - 26, width: Math.max(length, 45) + 14, height: 32, rx: 3}),
        svgNode('path', {d: `M15 ${bottom - 5}v5h${length}v-5`}),
        svgNode('text', {x: 15, y: bottom - 9}, scaleMiles + ' mi'),
      );
    }

    function drawRoadLabels(highways, otherRoads, occupied) {
      const candidates = new Map();
      const quota = showDetail ? Math.max(3, Math.floor(width * height / 31000))
        : clamp(Math.floor(width * height / 105000), 2, 6);
      for (const [roads, highway] of [[highways, true], [otherRoads, false]]) {
        for (const road of roads) {
          const route = road.name.match(numberedRoute);
          if (!showDetail && !route) continue;
          const minScale = showDetail ? (highway ? 285 : route ? 620 : 1020) : (highway ? 325 : 750);
          if (scale < minScale) continue;
          let name = road.name;
          if (!showDetail) {
            const prefix = route[1].toUpperCase();
            name = prefix + (prefix === 'I' ? '-' : ' ') + route[2];
          }
          const rank = highway ? 0 : route ? 1 : 2;
          const {points} = road;
          const halfWidth = (labelWidth(name, rank < 2 ? '700 11px' : '600 10px') + 10) / 2;
          for (let i = 1; i < points.length; i++) {
            const [ax, ay] = screen(...points[i - 1]);
            const [bx, by] = screen(...points[i]);
            const length = Math.hypot(bx - ax, by - ay);
            if (length < 9) continue;
            for (const t of [.5, .24, .76]) {
              const x = ax + (bx - ax) * t, y = ay + (by - ay) * t;
              const box = [x - halfWidth, y - 8, x + halfWidth, y + 8];
              if (box[0] < 10 || box[1] < 10 || box[2] > width - 10 || box[3] > height - 12
                || occupied.some((other) => overlaps(other, box))) continue;
              const score = Math.min(length, 120) - .065 * Math.hypot(x - width / 2, y - height / 2);
              const list = candidates.get(name) || [];
              if (list.length < 4 || score > list.at(-1).score) {
                list.push({name, x, y, box, score, rank});
                list.sort((a, b) => b.score - a.score);
                if (list.length > 4) list.pop();
                candidates.set(name, list);
              }
            }
          }
        }
      }

      const items = [];
      const ranked = [...candidates.values()].sort(([a], [b]) => a.rank - b.rank || b.score - a.score);
      for (const list of ranked) {
        const spot = list.find(({box}) => !occupied.some((other) => overlaps(other, box)));
        if (!spot) continue;
        occupied.push(spot.box);
        items.push(svgNode('text', {x:spot.x, y:spot.y, class:spot.rank < 2 ? 'js-map-route-label' : ''}, spot.name));
        if (items.length >= quota) break;
      }
      roadLabels.replaceChildren(...items);
    }

    function visiblePositions() {
      return mapped.filter(({projected}) => {
        const [x, y] = screen(...projected);
        return x >= 0 && y >= 0 && x <= width && y <= height;
      });
    }

    function clusterPositions(visible) {
      const sites = new Map();
      for (const entry of visible) {
        let site = sites.get(entry.site);
        if (!site) {
          const [x, y] = screen(...entry.projected);
          site = {x, y, entries: []};
          sites.set(entry.site, site);
        }
        site.entries.push(entry);
      }
      const groups = [];
      const selectedSite = visible.find(({job}) => job.id === selection?.jobId)?.site;
      for (const [key, site] of sites) {
        const selected = key === selectedSite;
        const [x, y] = [site.x, site.y];
        const nearest = selected ? null : groups.find((group) =>
          !group.selected && Math.hypot(group.x - x, group.y - y) < 44);
        if (nearest) {
          nearest.sites.push(site);
          nearest.entries.push(...site.entries);
          nearest.x += (x - nearest.x) / nearest.sites.length;
          nearest.y += (y - nearest.y) / nearest.sites.length;
        } else {
          groups.push({x, y, entries:[...site.entries], sites:[site], selected});
        }
      }
      for (const group of groups) {
        const applied = group.entries.filter(({job}) => job.status === 'applied').length;
        group.type = group.sites.length > 1 ? 'cluster' : group.entries.length > 1 ? 'site' : 'job';
        group.applied = applied;
        group.markerHalfWidth = group.type === 'site' ? (applied && applied < group.entries.length ? 33 : 24) : 18;
        group.markerX = clamp(group.x, group.markerHalfWidth, width - group.markerHalfWidth);
        group.markerY = clamp(group.y, 18, height - 18);
      }
      return groups;
    }

    function activateMarker(group, event) {
      if (group.type === 'cluster' && scale < maximumScale) {
        const [x, y] = [group.x, group.y];
        center = [center[0] + (x - width / 2) / scale, center[1] + (y - height / 2) / scale];
        zoom(1.8);
        return;
      }
      const current = group.entries.find(({job}) => job.id === selection?.jobId);
      showSelection(group.entries, current?.job.id ?? group.entries[0].job.id, event);
    }

    function updateMarkers(groups) {
      const remaining = new Set();
      for (const group of groups) {
        const {entries, sites, type, applied, selected, markerX, markerY} = group;
        const ids = entries.map(({job}) => job.id);
        const key = JSON.stringify([type, ...ids]);
        let record = markers.get(key);
        if (!record) {
          const className = type === 'cluster' ? 'js-map-marker-cluster' : type === 'site' ? 'js-map-marker-group' : '';
          const control = button('', `js-map-marker ${className}`, (event) => activateMarker(markers.get(key).group, event));
          if (ids.length === 1) control.dataset.mapJobId = ids[0];
          else control.dataset.mapGroup = key;
          record = {control, group, applied:-1};
          markers.set(key, record);
          overlay.append(control);
        }
        record.group = group;
        const {control} = record;
        if (applied !== record.applied) {
          record.applied = applied;
          control.replaceChildren();
          if (type !== 'cluster') {
            if (applied < entries.length) control.append(markerIcon(false));
            if (applied) control.append(markerIcon(true));
          }
          if (ids.length > 1) control.append(node('span', 'js-map-marker-count', String(ids.length)));
        }
        const {job, point} = entries[0];
        const zooms = type === 'cluster' && scale < maximumScale;
        const summary = type === 'job' ? `${job.title} at ${job.employer}, ${point.label}`
          : type === 'site' ? `${ids.length} positions in ${point.label}`
            : `${ids.length} positions across ${sites.length} locations`;
        const description = zooms ? `Zoom in on ${summary}` : summary;
        const status = type === 'job' ? (applied ? 'applied' : 'recommended') : `${applied} applied`;
        control.setAttribute('aria-label', zooms ? description : `${description}, ${status}`);
        control.title = description;
        if (zooms) {
          control.removeAttribute('aria-controls');
          control.removeAttribute('aria-pressed');
        } else {
          control.setAttribute('aria-controls', preview.id);
          control.setAttribute('aria-pressed', String(selected));
        }
        control.style.left = markerX + 'px';
        control.style.top = markerY + 'px';
        remaining.add(key);
      }
      for (const [key, {control}] of markers) {
        if (remaining.has(key)) continue;
        if (document.activeElement === control) surface.focus({preventScroll:true});
        control.remove();
        markers.delete(key);
      }
    }

    function draw() {
      frame = 0;
      if (!width || !height) return;
      const visible = visiblePositions();
      updateSidebar(visible);
      const groups = clusterPositions(visible);
      geography.setAttribute('transform', `translate(${width / 2 - center[0] * scale} ${height / 2 - center[1] * scale}) scale(${scale})`);
      details.style.display = scale > 130 ? '' : 'none';
      const view = [center[0] - width / (2 * scale), center[1] - height / (2 * scale),
        center[0] + width / (2 * scale), center[1] + height / (2 * scale)];
      const arterialsOpacity = clamp((scale - 175) / 100, 0, 1);
      contextRoads.group.style.opacity = String(arterialsOpacity);
      mainRoutes.group.style.opacity = String(arterialsOpacity);
      const showArterials = arterialsOpacity > 0;
      const streetStart = showDetail ? 1050 : 1550;
      const streetsOpacity = clamp((scale - streetStart) / 650, 0, 1);
      localRoads.group.style.opacity = String(streetsOpacity);
      localRoads.show(view, streetsOpacity > 0, false);
      const collectorsOpacity = showDetail ? Number(scale >= 200) : clamp((scale - 550) / 450, 0, 1);
      collectors.group.style.opacity = String(collectorsOpacity);
      const countyDetail = collectors.show(view, collectorsOpacity > 0, showDetail);
      const context = contextRoads.show(view, showArterials, showDetail);
      const overviewRoads = mainRoutes.show(view, showArterials);
      const highways = expressways.show(view, scale > 130);
      const occupied = drawLabels(groups, drawHome(groups));
      drawRoadLabels(highways, showDetail ? [...overviewRoads, ...context, ...countyDetail] : overviewRoads, occupied);
      drawScale();
      updateMarkers(groups);
    }

    function scheduleDraw() {
      if (!frame) frame = window.requestAnimationFrame(draw);
    }

    function setPreset(mode) {
      if (mode === 'home') {
        if (!home) return;
        preset = null;
        center = [...home];
        scheduleDraw();
        return;
      }
      preset = mode;
      if (!width || !height) return;
      const points = mode === 'local' && configuredBounds ? configuredBounds.map(([lng, lat]) => project(lng, lat))
        : mapped.length ? [...mapped.map(({projected}) => projected), ...(home ? [home] : [])]
          : localBounds.map(([lng, lat]) => project(lng, lat));
      const xs = points.map(([x]) => x);
      const ys = points.map(([, y]) => y);
      const west = Math.min(...xs), east = Math.max(...xs);
      const north = Math.min(...ys), south = Math.max(...ys);
      center = [(west + east) / 2, (north + south) / 2];
      scale = clamp(Math.min(
        Math.max(120, width - 80) / Math.max(east - west, .16),
        Math.max(120, height - 80) / Math.max(south - north, .16),
      ), minimumScale, 1600);
      scheduleDraw();
    }

    function move(dx, dy) {
      preset = null;
      center[0] = clamp(center[0] - dx / scale, -180, 180);
      center[1] = clamp(center[1] - dy / scale, -179.4, 179.4);
      scheduleDraw();
    }

    function zoom(factor, x = width / 2, y = height / 2) {
      const next = clamp(scale * factor, minimumScale, maximumScale);
      if (next === scale) return;
      preset = null;
      center[0] += (x - width / 2) * (1 / scale - 1 / next);
      center[1] += (y - height / 2) * (1 / scale - 1 / next);
      scale = next;
      scheduleDraw();
    }

    function updateDimensions() {
      const rect = viewport.getBoundingClientRect();
      const nextWidth = Math.round(rect.width);
      const nextHeight = Math.round(rect.height);
      if (!nextWidth || !nextHeight) return;
      if (nextWidth === width && nextHeight === height) return;
      width = nextWidth;
      height = nextHeight;
      surface.setAttribute('viewBox', `0 0 ${width} ${height}`);
      homeOverlay.setAttribute('viewBox', `0 0 ${width} ${height}`);
      if (preset) setPreset(preset);
      else scheduleDraw();
    }

    function jobRow(entry) {
      const {job, point} = entry;
      const item = node('li', 'js-map-role');
      const main = point ? button(job.title, 'js-map-role-link', (event) => {
        const matches = sidebarEntries.filter((candidate) => candidate.site === entry.site);
        showSelection(matches, job.id, event);
      }) : roleLink(job, 'js-map-role-link', job.title);
      if (point) {
        main.dataset.mapJobId = job.id;
        main.setAttribute('aria-controls', preview.id);
        main.setAttribute('aria-pressed', 'false');
      }
      const applied = job.status === 'applied';
      const register = job.register === 'other' ? 'Other Positions' : 'Main Positions';
      const status = node('span', 'js-map-role-status');
      status.append(markerIcon(applied), document.createTextNode((applied ? 'Applied' : 'Recommended') + ' · ' + register));
      const place = point ? placeLabel(point) : job.location || 'Worksite unknown';
      item.append(main, node('span', 'js-map-role-company', job.employer), node('span', 'js-map-role-place', place), status);
      return item;
    }

    function renderPreview(visible) {
      const selected = visible.find(({job}) => job.id === selection?.jobId);
      if (!selected) {
        if (!preview.hidden) {
          const restoreFocus = preview.contains(document.activeElement);
          preview.hidden = true;
          preview.replaceChildren();
          if (restoreFocus) sidebarHeading.focus({preventScroll:true});
        }
        selection = null;
        previewTrigger = null;
        previewJob = null;
        previewEntries = [];
        return;
      }

      const ids = new Set(selection.ids);
      const choices = visible.filter(({job}) => ids.has(job.id));
      if (previewJob === selected && choices.length === previewEntries.length
        && choices.every((entry, index) => entry === previewEntries[index])) return;

      previewJob = selected;
      previewEntries = choices;
      const {job, point} = selected;
      const active = preview.contains(document.activeElement) ? document.activeElement : null;
      const heading = node('h3', 'js-map-preview-title', job.title);
      heading.id = 'js-map-preview-title';
      heading.tabIndex = -1;
      const close = button('×', 'js-map-preview-close', () => {
        const trigger = previewTrigger;
        selection = null;
        if (trigger?.isConnected) trigger.focus({preventScroll:true});
        updateSidebar(sidebarEntries);
        scheduleDraw();
      });
      close.setAttribute('aria-label', 'Close position preview');
      const header = node('div', 'js-map-preview-header');
      header.append(heading, close);
      preview.replaceChildren(header);

      let options = null;
      if (choices.length > 1) {
        options = node('select', 'js-map-preview-list');
        options.setAttribute('aria-label', 'Choose a position here');
        for (const {job:choice} of choices) {
          const option = node('option', 'js-map-preview-choice', `${choice.title} · ${choice.employer}`);
          option.value = choice.id;
          options.append(option);
        }
        options.value = job.id;
        options.addEventListener('change', () => {
          const next = options.value;
          showSelection(previewEntries, next);
        });
        preview.append(options);
      }

      const commute = commuteFor(job);
      const commuteLine = node('p', 'js-map-preview-commute');
      commuteLine.append(node('strong', '', `Commute: ${commute.value}`));
      if (commute.note) commuteLine.append(node('span', '', commute.note));
      const open = roleLink(job, 'js-button js-map-preview-open', 'View position');
      preview.append(node('p', 'js-map-preview-company', job.employer),
        node('p', 'js-map-preview-place', placeLabel(point)), commuteLine, open);
      preview.hidden = false;
      if (active) {
        const nextFocus = active.classList.contains('js-map-preview-list') ? options
          : active.classList.contains('js-map-preview-close') ? close
            : active.classList.contains('js-map-preview-open') ? open : heading;
        (nextFocus || heading).focus({preventScroll:true});
      }
    }

    function updateSidebar(visible) {
      if (visible.length !== sidebarEntries.length || visible.some((entry, index) => entry !== sidebarEntries[index])) {
        const previousScroll = sidebarList.scrollTop;
        const active = sidebarList.contains(document.activeElement) ? document.activeElement : null;
        const ids = new Set(visible.map(({job}) => job.id));
        for (const [id, record] of sidebarRows) {
          if (ids.has(id)) continue;
          if (record.row.contains(active)) sidebarHeading.focus({preventScroll:true});
          record.row.remove();
          sidebarRows.delete(id);
        }
        visible.forEach((entry, index) => {
          const id = entry.job.id;
          let record = sidebarRows.get(id);
          if (record?.entry !== entry) {
            const row = jobRow(entry);
            if (record) record.row.replaceWith(row);
            record = {entry, row};
            sidebarRows.set(id, record);
            if (active?.dataset.mapJobId === id) row.querySelector('button').focus({preventScroll:true});
          }
          if (sidebarList.children[index] !== record.row) {
            sidebarList.insertBefore(record.row, sidebarList.children[index] || null);
          }
        });
        sidebarEntries = visible;
        sidebarList.scrollTop = previousScroll;
      }
      const title = `${visible.length} ${visible.length === 1 ? 'position' : 'positions'} in view`;
      if (sidebarHeading.textContent !== title) sidebarHeading.textContent = title;
      const empty = mapped.length ? 'Pan the map or fit positions to see more.' : 'No mapped positions match this filter.';
      if (sidebarEmpty.textContent !== empty) sidebarEmpty.textContent = empty;
      sidebarEmpty.hidden = visible.length > 0;
      renderPreview(visible);
      for (const [id, {row}] of sidebarRows) {
        const pressed = id === selection?.jobId;
        if (row.classList.contains('js-map-role-selected') !== pressed) {
          row.classList.toggle('js-map-role-selected', pressed);
          row.querySelector('button').setAttribute('aria-pressed', String(pressed));
        }
      }
    }

    function showSelection(entries, jobId, event) {
      selection = {ids:entries.map(({job}) => job.id), jobId};
      if (event) previewTrigger = event.currentTarget;
      updateSidebar(sidebarEntries);
      if (event?.detail === 0) preview.querySelector('h3')?.focus({preventScroll:true});
      scheduleDraw();
    }

    function selectFilter(status) {
      if (status === statusFilter) return;
      statusFilter = status;
      selection = null;
      if (preset === 'all') preset = null;
      filterButtons.forEach((control, key) => control.setAttribute('aria-pressed', String(key === status)));
      updatePositions();
      sidebarList.scrollTop = 0;
    }

    const plainButton = 'js-button js-button-secondary';
    sidebarHeader.append(sidebarHeading);
    sidebar.append(sidebarHeader, preview, sidebarList, sidebarEmpty);
    const fitButton = button('', 'js-map-zoom-button js-map-fit-button', () => setPreset('all'));
    const fitIcon = svgNode('svg', {viewBox:'0 0 24 24', 'aria-hidden':true});
    fitIcon.append(svgNode('path', {d:'M8 4H4v4m12-4h4v4m0 8v4h-4M4 16v4h4'}));
    fitButton.append(fitIcon);
    fitButton.setAttribute('aria-label', 'Fit positions');
    fitButton.title = 'Fit positions';
    const homeButton = button('', 'js-map-zoom-button js-map-home-button', () => setPreset('home'));
    homeButton.append(houseIcon());
    homeButton.setAttribute('aria-label', 'Center map on home');
    homeButton.title = 'Center on home';
    homeButton.hidden = true;
    const detailButton = button('Map detail', plainButton + ' js-map-detail-button', () => {
      showDetail = !showDetail;
      detailButton.setAttribute('aria-pressed', String(showDetail));
      panel.classList.toggle('js-map-detailed', showDetail);
      scheduleDraw();
    });
    detailButton.setAttribute('aria-pressed', 'false');
    detailButton.title = 'Show more streets and labels';
    const buttons = node('div', 'js-map-view-options');
    if (configuredBounds) buttons.append(button(preferredView.label || 'Local area', plainButton, () => setPreset('local')));
    buttons.append(detailButton);
    const stats = node('div', 'js-map-stats');
    stats.append(filters, count);
    sidebar.prepend(stats);
    const zoomControls = node('div', 'js-map-zoom');
    const zoomIn = button('+', 'js-map-zoom-button', () => zoom(1.45));
    const zoomOut = button('−', 'js-map-zoom-button', () => zoom(1 / 1.45));
    zoomIn.setAttribute('aria-label', 'Zoom in');
    zoomOut.setAttribute('aria-label', 'Zoom out');
    zoomControls.append(zoomIn, zoomOut, homeButton, fitButton);
    viewport.append(surface, overlay, homeOverlay, zoomControls, buttons);
    layout.append(viewport, sidebar);
    unmapped.append(unmappedHeading, unmappedList);
    panel.replaceChildren(layout, notes, unmapped);

    function pointerPosition(event) {
      const {left, top} = surface.getBoundingClientRect();
      return [event.clientX - left, event.clientY - top];
    }

    function pinch() {
      const [a, b] = pointers.values();
      return pointers.size === 2 && [Math.hypot(a[0] - b[0], a[1] - b[1]), (a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
    }

    surface.addEventListener('pointerdown', (event) => {
      if (event.button !== 0 || pointers.size >= 2) return;
      pointers.set(event.pointerId, pointerPosition(event));
      surface.setPointerCapture(event.pointerId);
      surface.classList.add('js-map-grabbing');
    });
    surface.addEventListener('pointermove', (event) => {
      if (!pointers.has(event.pointerId)) return;
      const before = pointers.get(event.pointerId);
      const oldPinch = pinch();
      const current = pointerPosition(event);
      pointers.set(event.pointerId, current);
      const newPinch = pinch();
      if (oldPinch && newPinch && oldPinch[0] > 0) {
        move(newPinch[1] - oldPinch[1], newPinch[2] - oldPinch[2]);
        zoom(newPinch[0] / oldPinch[0], newPinch[1], newPinch[2]);
      } else {
        move(current[0] - before[0], current[1] - before[1]);
      }
    });
    surface.addEventListener('lostpointercapture', (event) => {
      pointers.delete(event.pointerId);
      if (!pointers.size) surface.classList.remove('js-map-grabbing');
    });
    surface.addEventListener('wheel', (event) => {
      if (!event.ctrlKey && !event.metaKey) return;
      event.preventDefault();
      zoom(Math.exp(-clamp(event.deltaY, -160, 160) * .003), ...pointerPosition(event));
    }, {passive: false});
    surface.addEventListener('dblclick', (event) => zoom(1.55, ...pointerPosition(event)));
    const directions = {ArrowLeft:[42, 0], ArrowRight:[-42, 0], ArrowUp:[0, 42], ArrowDown:[0, -42]};
    surface.addEventListener('keydown', (event) => {
      if (directions[event.key]) move(...directions[event.key]);
      else if (event.key === '+' || event.key === '=') zoom(1.45);
      else if (event.key === '-') zoom(1 / 1.45);
      else if (event.key === 'Home') setPreset(home ? 'home' : 'local');
      else return;
      event.preventDefault();
    });
    new ResizeObserver(updateDimensions).observe(viewport);

    function updateHome(saved) {
      const valid = Number.isFinite(saved?.lat) && Number.isFinite(saved?.lng);
      const next = valid ? JSON.stringify([saved.lat, saved.lng, Boolean(saved.approximate)]) : '';
      if (next === homeSignature) return;
      homeSignature = next;
      home = valid ? project(saved.lng, saved.lat) : null;
      homeButton.hidden = !home;
      homeTitle.textContent = saved?.approximate ? 'Home (approximate)' : 'Home';
      scheduleDraw();
    }

    function updatePositions() {
      const visible = positions.filter(({job}) => statusFilter === 'all' || statusFilter === job.status);
      mapped = visible.filter(({point}) => point).sort((a, b) => a.point.label.localeCompare(b.point.label)
        || a.job.title.localeCompare(b.job.title));
      const unmappedRoles = visible.filter(({point}) => !point);
      count.textContent = mapped.length + ' of ' + visible.length + ' positions mapped';
      unmapped.hidden = !unmappedRoles.length;
      unmappedHeading.textContent = 'Positions without a map location (' + unmappedRoles.length + ')';
      unmappedList.replaceChildren(...unmappedRoles.map(jobRow));
      fitButton.disabled = !mapped.length;
      if (preset === 'all') setPreset(preset);
      else scheduleDraw();
    }

    function update(jobs, mapHome, commuteMetric) {
      if (typeof commuteMetric === 'function') commuteFor = commuteMetric;
      updateDimensions();
      updateHome(mapHome);
      const next = jobs.map((job) => {
        const point = window.JobMapLocations.resolve(job);
        return {job, point, projected: point && project(point.lng, point.lat), site: point && `${point.lng}/${point.lat}`};
      });
      const nextSignature = JSON.stringify(next.map(({job, point}) => [
        job.id, job.status, job.register, job.title, job.employer, job.location, job.assessments?.commute, point,
      ]));
      if (signature === nextSignature) return;
      signature = nextSignature;
      positions = next;
      updatePositions();
    }

    return {update};
  }

  window.jsPositionMap = {
    render(panel, jobs, mapHome, commuteMetric, preferredView) {
      if (!instances.has(panel)) instances.set(panel, makeMap(panel, preferredView));
      instances.get(panel).update(jobs, mapHome, commuteMetric);
    },
  };
})();
