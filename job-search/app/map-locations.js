(() => {
  const states = Object.entries({
    AL: 'Alabama', AK: 'Alaska', AZ: 'Arizona', AR: 'Arkansas', CA: 'California', CO: 'Colorado',
    CT: 'Connecticut', DE: 'Delaware', DC: 'District of Columbia', FL: 'Florida', GA: 'Georgia',
    HI: 'Hawaii', ID: 'Idaho', IL: 'Illinois', IN: 'Indiana', IA: 'Iowa', KS: 'Kansas',
    KY: 'Kentucky', LA: 'Louisiana', ME: 'Maine', MD: 'Maryland', MA: 'Massachusetts', MI: 'Michigan',
    MN: 'Minnesota', MS: 'Mississippi', MO: 'Missouri', MT: 'Montana', NE: 'Nebraska', NV: 'Nevada',
    NH: 'New Hampshire', NJ: 'New Jersey', NM: 'New Mexico', NY: 'New York', NC: 'North Carolina',
    ND: 'North Dakota', OH: 'Ohio', OK: 'Oklahoma', OR: 'Oregon', PA: 'Pennsylvania', PR: 'Puerto Rico',
    RI: 'Rhode Island', SC: 'South Carolina', SD: 'South Dakota', TN: 'Tennessee', TX: 'Texas',
    UT: 'Utah', VT: 'Vermont', VA: 'Virginia', WA: 'Washington', WV: 'West Virginia', WI: 'Wisconsin',
    WY: 'Wyoming',
  });
  const stateCodes = new Map(states.flatMap(([code, name]) => [[code.toLowerCase(), code], [name.toLowerCase(), code]]));
  const stateNames = states.map(([, name]) => name).sort((a, b) => b.length - a.length);
  const statePattern = new RegExp(`(?<![\\p{L}\\p{N}])(${[...stateNames, ...states.map(([code]) => code)].join('|')})(?![\\p{L}\\p{N}])`, 'giu');
  const indexes = new Map();

  function cityKey(value) {
    return value.normalize('NFKD').replace(/\p{M}|['’]/gu, '').toLowerCase()
      .replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
  }

  function stateIndex(state) {
    if (indexes.has(state)) return indexes.get(state);
    const data = window.JobMapPlaces?.[state];
    if (!data) return null;
    const cities = new Map();
    let maxWords = 0;
    for (const row of data.split('\n')) {
      const [name, lat, lng] = row.split('|');
      const key = cityKey(name);
      maxWords = Math.max(maxWords, key.split(' ').length);
      // An identical name can denote distinct places within one state.
      cities.set(key, cities.has(key) ? null : {
        lat: Number(lat), lng: Number(lng), label: `${name}, ${state}`, precision: 'city',
      });
    }
    const index = {cities, maxWords};
    indexes.set(state, index);
    return index;
  }

  function findCities(value) {
    const points = new Map();
    for (const match of value.matchAll(statePattern)) {
      const stateToken = match[1];
      // Lowercase words such as “in” and “or” are not postal codes.
      if (stateToken.length === 2 && stateToken !== stateToken.toUpperCase()) continue;
      const index = stateIndex(stateCodes.get(stateToken.toLowerCase()));
      if (!index) continue;
      const words = cityKey(value.slice(0, match.index)).split(' ');
      // Longest suffix keeps West Chicago distinct from Chicago.
      for (let count = Math.min(index.maxWords, words.length); count > 0; count--) {
        const key = words.slice(-count).join(' ');
        if (!index.cities.has(key)) continue;
        const point = index.cities.get(key);
        if (point) points.set(point.label, point);
        break;
      }
    }
    return points;
  }

  function commuteDestination(value) {
    try {
      const url = new URL(value);
      if (!['https:', 'http:'].includes(url.protocol) || !['www.google.com', 'google.com'].includes(url.hostname)) return '';
      if (!url.pathname.startsWith('/maps/')) return '';
      return url.searchParams.get('destination') || url.searchParams.get('query') || '';
    } catch {
      return '';
    }
  }

  function resolve(job) {
    const location = typeof job.location === 'string' ? job.location.trim() : '';
    if (!location || /^(?:fully\s+)?remote\b/i.test(location)) return null;
    const listed = findCities(location);
    const hasRemoteAlternative = /(?:\bor\b|\/)\s*(?:fully\s+)?remote\b/i.test(location);
    if (listed.size === 1 && !hasRemoteAlternative) return listed.values().next().value;
    if (!listed.size) return null;

    // When multiple worksites are listed, use the commute evidence's selected location only.
    const commute = findCities(commuteDestination(job.mapsUrl));
    if (commute.size !== 1) return null;
    const selected = listed.get(commute.keys().next().value);
    return selected ? {...selected, option: true} : null;
  }

  window.JobMapLocations = {resolve};
})();
