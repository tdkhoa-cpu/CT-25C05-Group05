// =========================================================================
// MARGINALIA OFFLINE MOCK BACKEND (local demo only; never ship as the real backend)
// To use: open index.html?mock=1 (MOCK_MODE defaults to false for the live server).
// =========================================================================
(function () {
  const mockDb = {
    sessionUser: null,
    elo: 1500,
    lastDelta: 0,
    params: { K: 16, halfLife: 30, tauSlip: 0.70, tauGap: 0.50, tauMastery: 0.85, gamma: 1.0, display_policy: 'relative' },
    docs: {
      CSC10007: [
        { id: 'doc_os_04', name: 'Lec 04 - Virtual Memory & Paging.pdf', slides: 48, hash: 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855', status: 'Verified Citation' },
        { id: 'doc_os_07', name: 'Lec 07 - Synchronization & Locks.pdf', slides: 36, hash: '7f83b16587009a008271e1948d39e31d47ae41e4649b934ca495991b7852b855', status: 'Verified Citation' },
        { id: 'doc_os_02', name: 'Lec 02 - Process Control Blocks.pdf', slides: 29, hash: '9b642a98f40192bc701f41e4649b934ca495991b7852b855e3b0c44298fc1c14', status: 'Verified Citation' }
      ],
      CSC10002: [
        { id: 'doc_ds_03', name: 'Lec 03 - Red-Black Trees & AVL.pdf', slides: 52, hash: '4c110a22e8913b994f1100aa27ae41e4649b934ca495991b7852b855e3b0c442', status: 'Verified Citation' },
        { id: 'doc_ds_06', name: 'Lec 06 - Graph Traversal & DAGs.pdf', slides: 41, hash: '1b993f1100aa4c110a22e89127ae41e4649b934ca495991b7852b855e3b0c442', status: 'Verified Citation' }
      ],
      CSC10008: [
        { id: 'doc_net_05', name: 'Lec 05 - TCP Congestion Control.pdf', slides: 60, hash: '2a884d9977b11b993f1100aa27ae41e4649b934ca495991b7852b855e3b0c442', status: 'Verified Citation' }
      ]
    },
    graphs: {
      CSC10007: {
        title: 'CSC10007: Operating Systems',
        nodes: [
          { id: 'phys_mem', label: 'Physical Memory', bkt: 0.95, x: 100, y: 210, prereqs: [], slides: 'Lec 01 (p. 4–12)', desc: 'Hardware RAM framing and memory addresses.' },
          { id: 'paging', label: 'Paging & Tables', bkt: 0.88, x: 250, y: 120, prereqs: ['phys_mem'], slides: 'Lec 03 (p. 8–24)', desc: 'Translation of logical to physical page numbers.' },
          { id: 'tlb', label: 'TLB Hardware Cache', bkt: 0.62, x: 420, y: 90, prereqs: ['paging'], slides: 'Lec 03 (p. 25–34)', desc: 'MMU hardware lookaside buffer cache.' },
          { id: 'virtual_mem', label: 'Virtual Memory', bkt: 0.34, x: 250, y: 300, prereqs: ['phys_mem'], slides: 'Lec 04 (p. 12–19)', desc: 'Abstraction isolating logical memory from RAM.' },
          { id: 'page_faults', label: 'Page Fault Handler', bkt: 0.28, x: 420, y: 260, prereqs: ['virtual_mem', 'paging'], slides: 'Lec 04 (p. 20–28)', desc: 'Trap handler fetching missing pages from disk.' },
          { id: 'page_repl', label: 'Page Replacement', bkt: 0.19, x: 600, y: 200, prereqs: ['page_faults'], slides: 'Lec 04 (p. 22–38)', desc: 'Eviction algorithms under memory pressure.' }
        ],
        edges: [
          { from: 'phys_mem', to: 'paging' },
          { from: 'phys_mem', to: 'virtual_mem' },
          { from: 'paging', to: 'tlb' },
          { from: 'paging', to: 'page_faults' },
          { from: 'virtual_mem', to: 'page_faults' },
          { from: 'page_faults', to: 'page_repl' }
        ]
      },
      CSC10002: {
        title: 'CSC10002: Data Structures & Algorithms',
        nodes: [
          { id: 'pointers', label: 'Pointers & Memory', bkt: 0.98, x: 120, y: 200, prereqs: [], slides: 'Lec 01 (p. 2–15)', desc: 'Direct RAM reference management.' },
          { id: 'trees', label: 'Binary Search Trees', bkt: 0.89, x: 300, y: 120, prereqs: ['pointers'], slides: 'Lec 03 (p. 1–20)', desc: 'Ordered dynamic search structures.' },
          { id: 'avl', label: 'AVL Rotations', bkt: 0.55, x: 500, y: 120, prereqs: ['trees'], slides: 'Lec 03 (p. 21–40)', desc: 'Self-balancing height constraints.' },
          { id: 'graphs', label: 'Graph Adjacency', bkt: 0.31, x: 300, y: 280, prereqs: ['pointers'], slides: 'Lec 06 (p. 5–18)', desc: 'Node-edge representations.' },
          { id: 'dag_sort', label: 'Topological Sort', bkt: 0.22, x: 500, y: 280, prereqs: ['graphs'], slides: 'Lec 06 (p. 19–35)', desc: 'Linear ordering of DAG dependencies.' }
        ],
        edges: [
          { from: 'pointers', to: 'trees' },
          { from: 'pointers', to: 'graphs' },
          { from: 'trees', to: 'avl' },
          { from: 'graphs', to: 'dag_sort' }
        ]
      },
      CSC10008: {
        title: 'CSC10008: Computer Networks',
        nodes: [
          { id: 'ip_address', label: 'IP Addressing', bkt: 0.92, x: 140, y: 200, prereqs: [], slides: 'Lec 02 (p. 1–18)', desc: 'Network layer logical addressing.' },
          { id: 'tcp_handshake', label: 'TCP 3-Way Handshake', bkt: 0.71, x: 340, y: 140, prereqs: ['ip_address'], slides: 'Lec 04 (p. 10–25)', desc: 'SYN, SYN-ACK, ACK connection state.' },
          { id: 'congestion', label: 'TCP Congestion Control', bkt: 0.38, x: 540, y: 200, prereqs: ['tcp_handshake'], slides: 'Lec 05 (p. 12–30)', desc: 'AIMD and slow start windowing.' }
        ],
        edges: [
          { from: 'ip_address', to: 'tcp_handshake' },
          { from: 'tcp_handshake', to: 'congestion' }
        ]
      }
    },
    quizPool: [
      {
        item_id: 'q_os_01',
        node_id: 'page_repl',
        concept: 'Page Replacement',
        difficulty: 'Elo 1480',
        title: 'Why does increasing page frame allocation from 3 to 4 in a FIFO page replacement scheme sometimes increase total page faults?',
        context: 'Reference String: [ 1, 2, 3, 4, 1, 2, 5, 1, 2, 3, 4, 5 ]',
        choices: [
          { id: 'A', text: 'A. FIFO does not preserve the stack property, meaning the set of pages in 3 frames is not guaranteed to be a subset of 4 frames.' },
          { id: 'B', text: 'B. The virtual address translation table overflows when 4 physical frames are mapped simultaneously.' },
          { id: 'C', text: 'C. Dirty pages are written back to disk asynchronously, causing artificial page fault stalls.' },
          { id: 'D', text: 'D. TLB miss penalties compound exponentially as physical frame count increases.' }
        ],
        correct: 'A',
        citation: 'Lec 04 p. 22',
        explanation: 'FIFO is not a stack algorithm. Unlike LRU or OPT, the resident page set for n frames is not always a subset of n+1 frames, producing Belady’s Anomaly.'
      },
      {
        item_id: 'q_os_02',
        node_id: 'tlb',
        concept: 'TLB Hardware Cache',
        difficulty: 'Elo 1520',
        title: 'If a system has a TLB hit rate of 98% (TLB access = 10ns, RAM access = 100ns), what is the effective memory access time (EMAT) assuming 1-level paging?',
        context: 'Single-level page table lookup',
        choices: [
          { id: 'A', text: 'A. 110 ns' },
          { id: 'B', text: 'B. 112 ns (10ns + 100ns + 0.02 * 100ns)' },
          { id: 'C', text: 'C. 198 ns' },
          { id: 'D', text: 'D. 210 ns' }
        ],
        correct: 'B',
        citation: 'Lec 03 p. 28',
        explanation: 'EMAT = (10ns + 100ns) + 0.02 * (100ns) = 112 ns.'
      },
      {
        item_id: 'q_os_03',
        node_id: 'virtual_mem',
        concept: 'Virtual Memory',
        difficulty: 'Elo 1390',
        title: 'What hardware element triggers a trap to the operating system when an invalid page table entry is accessed?',
        context: 'Address translation fault detection',
        choices: [
          { id: 'A', text: 'A. Memory Management Unit (MMU)' },
          { id: 'B', text: 'B. Disk Controller DMA' },
          { id: 'C', text: 'C. L1 Instruction Cache' },
          { id: 'D', text: 'D. Arithmetic Logic Unit (ALU)' }
        ],
        correct: 'A',
        citation: 'Lec 04 p. 14',
        explanation: 'The MMU inspects the valid/invalid bit in the page table entry and triggers a page-fault trap when the bit is invalid.'
      }
    ],
    quizIdx: 0,
    test: {
      id: 'test_03',
      title: 'Test 3 — Operating Systems & Virtual Memory',
      status: 'open',
      snapshot_label: 'Weights frozen from Test 2 snapshot · min 20 responses',
      items: [
        { id: 't1', concept: 'Page Replacement', title: 'Why can FIFO experience Belady’s Anomaly?', choices: [{ id: 'A', text: 'A. Lacks stack property' }, { id: 'B', text: 'B. Page table overflow' }, { id: 'C', text: 'C. TLB flush' }, { id: 'D', text: 'D. Disk thrashing' }], correct: 'A', pass_rate: '61%', responses: 34, weight_label: 'Right +13.9 · Wrong -16.1', points_right: 13.9, points_wrong: -16.1 },
        { id: 't2', concept: 'TLB Hardware Cache', title: 'Compute EMAT for 98% TLB hit rate, 10ns TLB, 100ns RAM.', choices: [{ id: 'A', text: 'A. 110 ns' }, { id: 'B', text: 'B. 112 ns' }, { id: 'C', text: 'C. 198 ns' }, { id: 'D', text: 'D. 210 ns' }], correct: 'B', pass_rate: '71%', responses: 12, weight_label: 'Equal weight (<20): +10.0 · -10.0', points_right: 10.0, points_wrong: -10.0 },
        { id: 't3', concept: 'Virtual Address Translation', title: 'Which part of a virtual address indexes the page table?', choices: [{ id: 'A', text: 'A. Page offset' }, { id: 'B', text: 'B. Virtual page number (VPN)' }, { id: 'C', text: 'C. Physical frame number' }, { id: 'D', text: 'D. Process ID' }], correct: 'B', pass_rate: '42%', responses: 41, weight_label: 'Right +15.8 · Wrong -14.2', points_right: 15.8, points_wrong: -14.2 }
      ]
    },
    activeMatch: null
  };

  // ---------------- accounts, sessions, per-user state ----------------
  const clone = o => JSON.parse(JSON.stringify(o));
  const BASE_GRAPHS = clone(mockDb.graphs);
  const users = {
    'student@university.edu': { id: 'stu_01', name: 'Alex Nguyen', role: 'student', password: 'password123' },
    'instructor@university.edu': { id: 'inst_01', name: 'Prof. Lin', role: 'instructor', password: 'password123' }
  };
  const failures = {};
  const MAX_FAILS = 5, WINDOW_MS = 10 * 60 * 1000, LOCK_MS = 15 * 60 * 1000, SESSION_MS = 12 * 60 * 60 * 1000;
  const SKEY = 'marginalia_mock_sessions';
  let sessions = {};
  try { sessions = JSON.parse(sessionStorage.getItem(SKEY) || '{}'); } catch (e) { sessions = {}; }
  const saveSessions = () => { try { sessionStorage.setItem(SKEY, JSON.stringify(sessions)); } catch (e) {} };
  const userState = {};
  function stateFor(id) {
    if (!userState[id]) {
      userState[id] = {
        elo: 1500,
        lastDelta: 0,
        lastMatchAt: Date.now(),
        graphs: clone(BASE_GRAPHS),
        confHist: [],
        testResult: null,
        activeMatch: null,
        completeDays: {},      // { [concept_id]: number (0..4) }
        dailySets: {},         // { [course_code]: dailySetObj }
        integrityEvents: [],   // [{ set_id, student_id, student_name, course_code, set_date, event_type }]
        mapDrafts: {}      // { [course_code]: draftObj }
      };
    }
    return userState[id];
  }
  function fail(status, code, msg) { const e = new Error(msg); e.status = status; e.code = code; throw e; }

  // ---------------- engine helpers (mirror the proposal) ----------------
  const BKT = { G: 0.25, S: 0.10, T: 0.15 };
  function bktUpdate(p, ok) {
    const post = ok ? p * (1 - BKT.S) / (p * (1 - BKT.S) + (1 - p) * BKT.G)
                    : p * BKT.S / (p * BKT.S + (1 - p) * (1 - BKT.G));
    return post + (1 - post) * BKT.T;
  }
  function findNode(st, id) {
    for (const c of Object.keys(st.graphs)) { const n = st.graphs[c].nodes.find(x => x.id === id); if (n) return { node: n, graph: st.graphs[c] }; }
    return null;
  }
  function ancestorsOf(g, id) {
    const seen = new Set(), stack = [id];
    while (stack.length) { const cur = stack.pop(); g.edges.filter(e => e.to === cur).forEach(e => { if (!seen.has(e.from)) { seen.add(e.from); stack.push(e.from); } }); }
    return [...seen].map(x => g.nodes.find(n => n.id === x));
  }
  const expectedScore = (a, b) => 1 / (1 + Math.pow(10, (b - a) / 400));
  const decayElo = (rating, idleDays, halfLife = mockDb.params.halfLife, baseline = 1500) => {
    const dt = Math.max(0, Number(idleDays) || 0);
    const hl = Math.max(1e-6, Number(halfLife) || 14);
    return baseline + (rating - baseline) * Math.pow(0.5, dt / hl);
  };

  function effectiveElo(st) {
    const idleDays = st.lastMatchAt ? (Date.now() - st.lastMatchAt) / 86400000 : 0;
    return Math.round(decayElo(st.elo, idleDays, mockDb.params.halfLife));
  }
  const COHORT = Array.from({ length: 41 }, (_, i) => 1700 - i * 22 - (i % 3) * 7);
  const OPPONENTS = [
    { name: 'Student #3318', elo: 1455 }, { name: 'Student #2740', elo: 1388 }, { name: 'Student #5012', elo: 1530 },
    { name: 'Student #1968', elo: 1305 }, { name: 'Student #6604', elo: 1602 }, { name: 'Student #4421', elo: 1410 }
  ];
  const SNAP = { t1: { c: 21, n: 34 }, t2: { c: 9, n: 12 }, t3: { c: 17, n: 41 } };
  const TB = 10, TMIN = 20;
  function weights(it) {
    const g = mockDb.params.gamma, sn = SNAP[it.id] || { c: 0, n: 0 };
    if (sn.n < TMIN) return { R: TB, P: -g * TB, mode: 'Equal', p: (sn.c + 1) / (sn.n + 2), n: sn.n };
    const p = (sn.c + 1) / (sn.n + 2);
    return { R: TB * (2 - p), P: -g * TB * (1 + p), mode: 'Difficulty', p, n: sn.n };
  }
  const r1 = x => Math.round(x * 10) / 10;

  window.mockApiRouter = async function (path, options = {}, stateRef = {}) {
    await new Promise(r => setTimeout(r, 120));
    const method = (options.method || 'GET').toUpperCase();
    const urlObj = new URL(path, 'http://mock.local');
    const pathname = urlObj.pathname;
    const body = options.body && !(options.body instanceof FormData) ? JSON.parse(options.body) : {};

    const now = Date.now();

    if (pathname === '/auth/login' && method === 'POST') {
      const email = String(body.email || '').trim().toLowerCase();
      if (!email || !body.password) fail(400, 'HTTP_ERROR', 'Email and password are required.');
      // DEMO-ONLY SHORTCUT: Any email containing "locked" simulates an administrative hold in offline mock mode (not present in server.py).
      if (/locked/.test(email)) fail(429, 'ACCOUNT_LOCKED', '[Demo mock shortcut] Simulated administrative hold for "locked" email. Contact your instructor.');
      const f = failures[email] || (failures[email] = { times: [], lockedUntil: 0 });
      if (f.lockedUntil > now) fail(429, 'ACCOUNT_LOCKED', `Too many failed attempts. Try again in ${Math.ceil((f.lockedUntil - now) / 60000)} minutes.`);
      const u = users[email];
      if (!u || u.password !== body.password) {
        f.times = f.times.filter(t => now - t < WINDOW_MS); f.times.push(now);
        if (f.times.length >= MAX_FAILS) { f.lockedUntil = now + LOCK_MS; f.times = []; fail(429, 'ACCOUNT_LOCKED', 'Too many failed attempts. This account is locked for 15 minutes.'); }
        fail(401, 'BAD_CREDENTIALS', 'Email or password is incorrect.');
      }
      f.times = [];
      const token = 'mock_session_' + Math.random().toString(36).slice(2) + now.toString(36);
      sessions[token] = { user: { id: u.id, name: u.name, email, role: u.role }, last: now };
      saveSessions();
      return { token };
    }

    if (pathname === '/auth/signup' && method === 'POST') {
      const email = String(body.email || '').trim().toLowerCase();
      if (!email || !body.password || !body.name) fail(400, 'HTTP_ERROR', 'Name, email, and password are required.');
      if (String(body.password).length < 8) fail(400, 'HTTP_ERROR', 'Password must be at least 8 characters.');
      if (users[email]) fail(409, 'HTTP_ERROR', 'An account with this email already exists.');
      const role = body.role === 'instructor' ? 'instructor' : 'student';
      if (role === 'instructor' && body.access_code !== 'INSTRUCTOR2026') {
        fail(403, 'HTTP_ERROR', 'Invalid instructor access code.');
      }
      const id = (role === 'instructor' ? 'inst_' : 'stu_') + (Object.keys(users).length + 1).toString().padStart(2, '0');
      users[email] = { id, name: body.name, role, password: body.password };
      const token = 'mock_session_' + Math.random().toString(36).slice(2) + now.toString(36);
      sessions[token] = { user: { id, name: body.name, email, role }, last: now };
      saveSessions();
      return { token };
    }

    if (pathname === '/auth/logout' && method === 'POST') {
      delete sessions[stateRef.token]; saveSessions();
      return { ok: true };
    }

    const sess = sessions[stateRef.token];
    if (!sess || now - sess.last > SESSION_MS) {
      if (sess) { delete sessions[stateRef.token]; saveSessions(); }
      if (typeof window.forceReturnToLogin === 'function') window.forceReturnToLogin('Not signed in. Your session expired — please sign in again.');
      fail(401, 'NOT_SIGNED_IN', 'Not signed in');
    }
    sess.last = now; saveSessions();
    const me = sess.user, st = stateFor(me.id);
    const ownerOk = id => id === me.id || id === me.name || me.role === 'instructor';

    if (pathname === '/auth/unlock' && method === 'POST') {
      if (me.role !== 'instructor') fail(403, 'HTTP_ERROR', 'Instructor role required to unlock accounts.');
      const target = String(body.email || '').trim().toLowerCase();
      delete failures[target];
      return { ok: true, email: target };
    }

    if (pathname === '/auth/me' && method === 'GET') {
      return { id: me.id, name: me.name, email: me.email, role: me.role };
    }

    const deleteDocMatch = pathname.match(/^\/courses\/([^/]+)\/documents\/([^/]+)$/);
    if (deleteDocMatch && method === 'DELETE') {
      const docId = decodeURIComponent(deleteDocMatch[2]);
      if (Array.isArray(mockState.documents)) {
        mockState.documents = mockState.documents.filter((d) => String(d.id) !== docId);
      }
      return mockResponse(200, { deleted: true, document_id: docId });
    }
    
    if (pathname === '/slides/search' && method === 'GET') {
      const q = (urlObj.searchParams.get('q') || '').toLowerCase();
      const course = urlObj.searchParams.get('course') || 'CSC10007';
      const list = (mockDb.docs[course] || []).filter(d =>
        (d.scope || 'course_shared') === 'course_shared' || (d.scope === 'student_private' && d.owner_id === me.id)
      );
      const results = list.filter(d => d.name.toLowerCase().includes(q) || d.hash.toLowerCase().includes(q));
      return {
        results,
        course_shared: results.filter(d => (d.scope || 'course_shared') === 'course_shared'),
        student_private: results.filter(d => d.scope === 'student_private')
      };
    }

    if (pathname === '/slides/upload' && method === 'POST') {
      const file = options.body instanceof FormData ? options.body.get('file') : null;
      const course = options.body instanceof FormData ? (options.body.get('course') || 'CSC10007') : 'CSC10007';
      const reqScope = options.body instanceof FormData ? options.body.get('scope') : null;
      const scope = reqScope || (me.role === 'instructor' ? 'course_shared' : 'student_private');
      if (scope === 'course_shared' && me.role !== 'instructor') {
        fail(403, 'HTTP_ERROR', 'Only instructors can upload shared course slides.');
      }
      const newDoc = {
        id: 'doc_' + Date.now(),
        name: file ? file.name : 'Uploaded_Notes.pdf',
        slides: 24,
        hash: 'a94a8fe5ccb19ba61c4c0873d391e987982fbbd3e3b0c44298fc1c149afbf4c8',
        scope,
        owner_id: scope === 'student_private' ? me.id : null,
        status: 'Verified Citation',
        notice: scope === 'course_shared'
          ? 'The concept map may be out of date. Build a draft when you are ready.'
          : 'Saved to your private notes. Only you can access this document.'
      };
      if (!mockDb.docs[course]) mockDb.docs[course] = [];
      mockDb.docs[course].unshift(newDoc);
      return newDoc;
    }

    if (pathname.startsWith('/mastery/') && method === 'GET') {
      const sid = decodeURIComponent(pathname.split('/')[2] || '');
      if (!ownerOk(sid)) fail(403, 'HTTP_ERROR', 'You can only view your own mastery.');
      const course = urlObj.searchParams.get('course') || 'CSC10007';
      return (stateFor(sid === me.name ? me.id : sid).graphs[course]) || stateFor(me.id).graphs.CSC10007;
    }

    if (pathname.startsWith('/standing/') && method === 'GET') {
      const sid = decodeURIComponent(pathname.split('/')[2] || '');
      if (!ownerOk(sid)) fail(403, 'HTTP_ERROR', 'You can only view your own standing.');
      const s = stateFor(sid === me.name ? me.id : sid);
      const shownElo = effectiveElo(s);
      const rank = COHORT.filter(e => e > shownElo).length + 1, n = COHORT.length + 1;
      return {
        elo: shownElo,
        stored_elo: s.elo,
        percentile_band: `Top ${Math.max(1, Math.round(rank / n * 100))}%`,
        exact_rank: rank,
        cohort_size: n,
        display_policy: mockDb.params.display_policy,
        last_delta: s.lastDelta
      };
    }

    if (pathname === '/parameters' && method === 'GET') {
      return { ...mockDb.params };
    }

    if (pathname === '/parameters' && (method === 'POST' || method === 'PUT')) {
      if (me.role !== 'instructor') fail(403, 'HTTP_ERROR', 'Instructor role required.');
      const ranges = { K: [8, 64], halfLife: [7, 30], tauSlip: [0.5, 0.99], tauGap: [0.05, 0.6], tauMastery: [0, 1], gamma: [0.5, 2] };
      const next = { ...mockDb.params };
      for (const k of Object.keys(ranges)) {
        if (body[k] === undefined) continue;
        const v = Number(body[k]);
        if (!Number.isFinite(v) || v < ranges[k][0] || v > ranges[k][1]) fail(400, 'HTTP_ERROR', `${k} must be between ${ranges[k][0]} and ${ranges[k][1]}.`);
        next[k] = v;
      }
      if (next.tauMastery <= next.tauGap) fail(400, 'HTTP_ERROR', 'Mastery threshold must be above gap threshold.');
      if (body.display_policy !== undefined) {
        if (!['relative', 'absolute'].includes(body.display_policy)) fail(400, 'HTTP_ERROR', 'display_policy must be relative or absolute.');
        next.display_policy = body.display_policy;
      }
      if (next.tauGap >= next.tauSlip) fail(400, 'HTTP_ERROR', 'tauGap must be lower than tauSlip.');
      mockDb.params = next;
      return { ...mockDb.params };
    }

    if (pathname === '/quiz/generate' && method === 'GET') {
      const concept = (urlObj.searchParams.get('concept') || '').toLowerCase();
      const found = mockDb.quizPool.find(q => concept && q.concept.toLowerCase().includes(concept));
      const item = found || mockDb.quizPool[mockDb.quizIdx++ % mockDb.quizPool.length];
      return {
        item_id: item.item_id,
        concept: item.concept,
        difficulty: item.difficulty,
        title: item.title,
        context: item.context,
        choices: item.choices,
        citation: item.citation
      };
    }

    if (pathname === '/quiz/submit' && method === 'POST') {
      const item = mockDb.quizPool.find(q => q.item_id === body.item_id);
      if (!item) fail(404, 'HTTP_ERROR', 'Unknown question.');
      if (!['A', 'B', 'C', 'D'].includes(body.choice)) fail(400, 'HTTP_ERROR', 'Choose one of A, B, C or D.');
      const conf = body.confidence === 'High' ? 'High' : 'Low';
      const found = findNode(st, item.node_id);
      if (!found) fail(404, 'HTTP_ERROR', 'Concept not found.');
      const { node, graph } = found;
      const correct = body.choice === item.correct;
      const prior = node.bkt;
      const posterior = +bktUpdate(prior, correct).toFixed(2);
      node.bkt = posterior;
      st.confHist.push(conf);
      const last5 = st.confHist.slice(-5);
      const constant = last5.length === 5 && last5.every(c => c === last5[0]);

      let confNote;
      if (constant) confNote = 'Confidence ignored this session: same answer five times in a row, so advice uses correctness only.';
      else if (conf === 'High') confNote = correct ? 'High confidence matches an accurate answer.' : 'High confidence with a wrong answer: probable misconception, flagged for priority review.';
      else confNote = correct ? 'Low confidence noted; one more correct answer is needed before mastery is trusted.' : 'Low confidence with a wrong answer: probable knowledge gap, searching prerequisites.';

      let diagnosis;
      if (correct) {
        diagnosis = { status: 'Mastery Evidence', root_concept: node.label, confidence_note: confNote, message: `Mastery on ${node.label}: ${prior.toFixed(2)} to ${posterior.toFixed(2)}.` };
      } else {
        const anc = ancestorsOf(graph, node.id);
        const { tauSlip, tauGap } = mockDb.params;
        if (!anc.length) {
          diagnosis = { status: 'Uncertain Gap', root_concept: node.label, confidence_note: confNote, message: `${node.label} has no recorded prerequisites. Review its own slides (${node.slides}).` };
        } else {
          const root = anc.reduce((a, b) => (a.bkt <= b.bkt ? a : b));
          if (anc.every(a => a.bkt >= tauSlip)) {
            diagnosis = { status: 'Slip Noise', root_concept: root.label, confidence_note: confNote, message: `Every prerequisite is at or above ${tauSlip}, so this looks like a slip, not a missing foundation.` };
          } else if (root.bkt < tauGap) {
            diagnosis = { status: 'Confirmed Gap', root_concept: root.label, confidence_note: confNote, message: `${node.label} builds on ${root.label} (P(L) = ${root.bkt.toFixed(2)} < τ_gap = ${tauGap}). Reviewing ${root.slides} will make this click.` };
          } else {
            diagnosis = { status: 'Uncertain Gap', root_concept: root.label, confidence_note: confNote, message: `${root.label} (P(L) = ${root.bkt.toFixed(2)}) is the weakest prerequisite. Answer one quick check question to confirm.` };
          }
        }
      }
      return {
        correct,
        correct_choice: item.correct,
        explanation: item.explanation,
        citation: item.citation,
        updated_mastery: { prior, posterior },
        diagnosis
      };
    }

    if (pathname === '/explain/remediation' && method === 'POST') {
      return {
        explanation: 'Review how virtual page numbers (VPN) map to physical frames before applying FIFO queue eviction. When frame count increases from 3 to 4, FIFO lacks the stack property so older pages are evicted out of subset order.',
        citation: 'Lec 04 p. 14, p. 22'
      };
    }

    if (pathname === '/tutor/ask' && method === 'POST') {
      const q = (body.question || '').toLowerCase();
      if (q.includes('quantum') || q.includes('blockchain') || q.includes('unrelated')) {
        return { answer: 'not enough material', citations: [] };
      }
      return {
        answer: 'In FIFO page replacement, pages are evicted in arrival order without tracking recency. Because FIFO does not satisfy the stack property, allocating 4 frames instead of 3 can cause 10 page faults instead of 9 on the reference string [1,2,3,4,1,2,5,1,2,3,4,5].',
        citations: ['Lec 04 p. 22', 'Lec 04 p. 14']
      };
    }

    const testView = () => ({
      id: mockDb.test.id,
      title: mockDb.test.title,
      status: mockDb.test.status,
      snapshot_label: mockDb.test.snapshot_label,
      items: mockDb.test.items.map(it => {
        const w = weights(it);
        return {
          id: it.id, concept: it.concept, title: it.title, choices: it.choices,
          pass_rate: Math.round(w.p * 100) + '%', responses: w.n,
          weight_label: w.mode === 'Equal' ? `Equal weight (under ${TMIN}): +${TB} · ${r1(w.P)}` : `Right +${r1(w.R)} · Wrong ${r1(w.P)}`,
          points_right: r1(w.R), points_wrong: r1(w.P)
        };
      })
    });

    if (pathname === '/tests/current' && method === 'GET') {
      return testView();
    }

    if (pathname.startsWith('/tests/') && pathname.endsWith('/submit') && method === 'POST') {
      if (pathname.split('/')[2] !== mockDb.test.id) fail(404, 'HTTP_ERROR', 'Unknown test.');
      if (mockDb.test.status === 'closed') fail(409, 'HTTP_ERROR', 'This test is closed.');
      if (st.testResult) fail(409, 'HTTP_ERROR', 'You have already submitted this test.');
      const answers = body.answers || {};
      let total = 0;
      const breakdown = mockDb.test.items.map(it => {
        const w = weights(it), ans = answers[it.id];
        if (!ans) return { item_id: it.id, status: 'Skipped', weight_mode: w.mode, points: 0 };
        const ok = ans === it.correct, pts = r1(ok ? w.R : w.P);
        total += pts;
        return { item_id: it.id, status: ok ? 'Right' : 'Wrong', weight_mode: w.mode, points: pts };
      });
      st.testResult = { total: r1(total), breakdown };
      return { total: r1(total), breakdown, note: 'Weights frozen from snapshot. Elo and BKT mastery unchanged.' };
    }

    if (pathname.startsWith('/tests/') && pathname.endsWith('/close') && method === 'POST') {
      if (me.role !== 'instructor') fail(403, 'HTTP_ERROR', 'Instructor role required.');
      mockDb.test.status = 'closed';
      return { ok: true, status: 'closed' };
    }

    if (pathname === '/match/find' && method === 'POST') {
      const cands = OPPONENTS.filter(o => Math.abs(o.elo - st.elo) <= 150).sort((a, b) => Math.abs(a.elo - st.elo) - Math.abs(b.elo - st.elo));
      if (!cands.length) fail(404, 'HTTP_ERROR', 'No opponent within 150 Elo right now. Try again later.');
      const opp = cands[0], E = expectedScore(st.elo, opp.elo);
      const items = mockDb.quizPool.slice(0, 3);
      st.activeMatch = { match_id: 'match_' + Date.now(), opp, E, items, done: false };
      return {
        match_id: st.activeMatch.match_id,
        opponent: { name: opp.name, elo: opp.elo },
        expected_score: +E.toFixed(3),
        questions: items.map(q => ({ item_id: q.item_id, title: q.title, choices: q.choices }))
      };
    }

    if (pathname.startsWith('/match/') && pathname.endsWith('/submit') && method === 'POST') {
      const am = st.activeMatch;
      if (!am || am.match_id !== pathname.split('/')[2]) fail(404, 'HTTP_ERROR', 'Match not found for this account.');
      if (am.done) fail(409, 'HTTP_ERROR', 'This match is already finished.');
      const answers = body.answers || [];
      if (answers.length !== am.items.length || answers.some(a => !a)) fail(400, 'HTTP_ERROR', 'Answer every question first.');
      let yc = 0, oc = 0;
      const pOpp = Math.min(0.9, Math.max(0.15, 0.5 + (am.opp.elo - 1500) / 1000));
      am.items.forEach((q, i) => { if (answers[i] === q.correct) yc++; if (Math.random() < pOpp) oc++; });
      const S = yc > oc ? 1 : (yc === oc ? 0.5 : 0);
      const before = st.elo, delta = Math.round(mockDb.params.K * (S - am.E));
      st.elo = Math.max(1000, before + delta);
      st.lastDelta = delta;
      am.done = true;
      const outcome = S === 1 ? 'Win' : (S === 0.5 ? 'Draw' : 'Loss');
      return {
        outcome, your_score: yc, opponent_score: oc,
        expected_score: +am.E.toFixed(3), actual_score: S,
        elo_before: before, elo_after: st.elo, elo_delta: delta,
        note: S === 1 && am.E < 0.5 ? 'Upset: a win against a stronger opponent gains more.' : (S === 0 && am.E > 0.5 ? 'A loss to a weaker opponent costs more.' : 'Change matches how likely this result was.'),
       mastery_note: 'Mastery unchanged: head-to-head matches update Elo only.'
      };
    }

    // 3. Course & Concept endpoints (mirrors backend/app/routers/courses.py)
    if (pathname === '/courses' && method === 'GET') {
      return Object.entries(st.graphs).map(([code, g]) => ({
        course_code: code,
        title: g.title
      }));
    }
    if (pathname.startsWith('/courses/') && pathname.endsWith('/concepts') && method === 'GET') {
      const code = decodeURIComponent(pathname.split('/')[2] || 'CSC10007');
      const g = st.graphs[code] || st.graphs.CSC10007;
      return g.nodes.map(n => ({
        concept_id: n.id,
        label: n.label,
        prerequisites: n.prereqs,
        slides: n.slides
      }));
    }

    // 4. Student Score-Stream Isolation endpoints (mirrors backend/app/routers/students.py)
    if (pathname.startsWith('/students/') && method === 'GET') {
      const parts = pathname.split('/');
      const sid = decodeURIComponent(parts[2] || '');
      const sub = parts[3] || '';
      if (!ownerOk(sid)) fail(403, 'HTTP_ERROR', 'You can only view your own records.');
      const target = stateFor(sid === me.name ? me.id : sid);
      if (sub === 'mastery') {
      const course = urlObj.searchParams.get('course') || 'CSC10007';
      const g = target.graphs[course] || target.graphs.CSC10007;
      return {
        student_id: sid,
        course_code: course,
        concepts: g.nodes.map(n => {
          const days = target.completeDays[n.id] || (n.bkt >= mockDb.params.tauMastery ? 4 : 0);
          const mastery_label = (n.bkt >= mockDb.params.tauMastery && days >= 4)
            ? 'Mastered'
            : (n.bkt >= 0.40 ? 'Developing' : 'Needs Review');
          return {
            concept_id: n.id,
            label: n.label,
            mastery: n.bkt,
            mastery_label,
            complete_days: days,
            days_required: 4
          };
        })
      };
    }
      if (sub === 'elo') {
        return { student_id: sid, elo: target.elo, last_delta: target.lastDelta };
      }
      if (sub === 'matches') {
        return { student_id: sid, matches: target.matchHist || [] };
      }
      if (sub === 'test-scores') {
        return { student_id: sid, scores: target.testResult ? [target.testResult] : [] };
      }
    }

    if (pathname === '/flashcards/generate' && method === 'POST') {
      const lesson = mockDb.quizPool.find(q => q.concept === body.concept);
      return { cards: lesson ? [{ front: lesson.title, back: lesson.explanation, source: 'Demo fixture' }] : [] };
    }

    if (pathname === '/pools/generate' && method === 'POST') {
      if (me.role !== 'instructor') fail(403, 'HTTP_ERROR', 'Instructor role required.');
      const pool_date = new Date(Date.now() + 7 * 3600000).toISOString().slice(0, 10);
      return { pool_date, question_count: mockDb.quizPool.length, reused: true };
    }

    if (pathname === '/daily-sets/start' && method === 'POST') {
      const course = body.course || body.course_code || 'CSC10007';
      const today = new Date(Date.now() + 7 * 3600000).toISOString().slice(0, 10);
      if (!st.dailySets[course] || st.dailySets[course].set_date !== today) {
        const items = Array.from({ length: 10 }, (_, idx) => {
          const q = mockDb.quizPool[idx % mockDb.quizPool.length];
          return {
            position: idx + 1,
            pool_question_id: q.item_id,
            concept_id: q.node_id,
            concept_label: q.concept,
            question_type: idx === 8 ? 'fill_blank' : (idx === 9 ? 'short_essay' : 'mcq'),
            stem: q.title,
            choices: idx < 8 ? q.choices : null,
            status: idx === 0 ? 'active' : 'pending',
            time_limit_s: 60,
            remaining_s: 60,
            started_at: idx === 0 ? Date.now() : null
          };
        });
        st.dailySets[course] = {
          set_id: Math.floor(100 + Math.random() * 900),
          course_code: course,
          set_date: today,
          status: 'open',
          flagged: false,
          items
        };
      }
      return st.dailySets[course];
    }

    if (pathname.startsWith('/daily-sets/') && pathname.endsWith('/submit') && method === 'POST') {
      const parts = pathname.split('/');
      const setId = Number(parts[2]);
      const pos = Number(parts[4]);
      const ds = Object.values(st.dailySets).find(s => s.set_id === setId);
      if (!ds) fail(404, 'HTTP_ERROR', 'Daily set not found.');
      const item = ds.items.find(it => it.position === pos);
      if (!item) fail(404, 'HTTP_ERROR', 'Item not found.');
      const elapsedS = item.started_at ? (Date.now() - item.started_at) / 1000 : 0;
      const baseQ = mockDb.quizPool.find(q => q.item_id === item.pool_question_id) || mockDb.quizPool[0];
      if (elapsedS > item.time_limit_s + 2 || (body.timed_out && elapsedS >= item.time_limit_s)) {
        item.status = 'timed_out';
      } else {
        const ok = item.question_type === 'mcq'
          ? String(body.answer || '').toUpperCase() === baseQ.correct
          : String(body.answer || '').trim().length >= 3;
        item.status = ok ? 'correct' : 'incorrect';
        const found = findNode(st, item.concept_id);
        if (found) found.node.bkt = +bktUpdate(found.node.bkt, ok).toFixed(2);
      }
      const next = ds.items.find(it => it.status === 'pending');
      if (next) {
        next.status = 'active';
        next.started_at = Date.now();
      } else {
        ds.status = 'complete';
        const touched = new Set(ds.items.map(it => it.concept_id));
        touched.forEach(cid => { st.completeDays[cid] = Math.min(4, (st.completeDays[cid] || 0) + 1); });
      }
      return { status: item.status, feedback: item.status === 'timed_out' ? 'Timed out (not sent to BKT).' : baseQ.explanation };
    }

    if (pathname.startsWith('/daily-sets/') && pathname.endsWith('/integrity') && method === 'POST') {
      const setId = Number(pathname.split('/')[2]);
      const ds = Object.values(st.dailySets).find(s => s.set_id === setId);
      if (!ds) fail(404, 'HTTP_ERROR', 'Daily set not found.');
      st.integrityEvents.push({
        set_id: setId,
        student_id: me.id,
        student_name: me.name,
        course_code: ds.course_code,
        set_date: ds.set_date,
        event_type: body.event_type || 'unknown'
      });
      const count = st.integrityEvents.filter(e => e.set_id === setId).length;
      if (count >= 3) ds.flagged = true;
      return { ok: true, event_count: count, flagged: ds.flagged };
    }

    if (pathname === '/integrity/flagged' && method === 'GET') {
      if (me.role !== 'instructor') fail(403, 'HTTP_ERROR', 'Instructor role required.');
      const bySet = {};
      Object.values(userState).forEach(uSt => {
        (uSt.integrityEvents || []).forEach(ev => {
          if (!bySet[ev.set_id]) {
            bySet[ev.set_id] = {
              set_id: ev.set_id,
              student_id: ev.student_id,
              student_name: ev.student_name,
              course_code: ev.course_code,
              set_date: ev.set_date,
              event_count: 0,
              event_types: []
            };
          }
          bySet[ev.set_id].event_count += 1;
          if (!bySet[ev.set_id].event_types.includes(ev.event_type)) {
            bySet[ev.set_id].event_types.push(ev.event_type);
          }
        });
      });
      return { flagged_sets: Object.values(bySet).filter(r => r.event_count >= 3) };
    }

    // 5. Concept Map Builder Routes (/concept-map/build, /concept-map/draft, approve, reject)
    if (pathname === '/concept-map/build' && method === 'POST') {
      if (me.role !== 'instructor') fail(403, 'HTTP_ERROR', 'Instructor role required.');
      const course = body.course || body.course_code || 'CSC10007';
      const draft = {
        id: Math.floor(10 + Math.random() * 90),
        course_code: course,
        status: 'pending',
        diff: {
          added_concepts: [{ id: 'thrashing', label: 'Thrashing & Working Sets' }],
          updated_concepts: [{ id: 'page_repl', label: 'Page Replacement' }],
          removed_concepts: []
        }
      };
      mockDb.mapDrafts = mockDb.mapDrafts || {};
      mockDb.mapDrafts[course] = draft;
      return { draft_id: draft.id, status: 'pending', diff: draft.diff };
    }

    if (pathname === '/concept-map/draft' && method === 'GET') {
      if (me.role !== 'instructor') fail(403, 'HTTP_ERROR', 'Instructor role required.');
      const course = urlObj.searchParams.get('course') || 'CSC10007';
      const draft = (mockDb.mapDrafts && mockDb.mapDrafts[course]) || null;
      return { draft, diff: draft ? draft.diff : null };
    }

    if (pathname.startsWith('/concept-map/draft/') && pathname.endsWith('/approve') && method === 'POST') {
      if (me.role !== 'instructor') fail(403, 'HTTP_ERROR', 'Instructor role required.');
      const draftId = Number(pathname.split('/')[3]);
      for (const [course, d] of Object.entries(mockDb.mapDrafts || {})) {
        if (d && d.id === draftId) {
          Object.values(userState).forEach(uSt => {
            const g = uSt.graphs[course];
            if (g && !g.nodes.some(n => n.id === 'thrashing')) {
              g.nodes.push({
                id: 'thrashing',
                label: 'Thrashing & Working Sets',
                bkt: 0.30,
                x: 600,
                y: 310,
                prereqs: ['page_repl'],
                slides: 'Lec 04 (p. 39–46)',
                desc: 'Excessive paging when working set exceeds physical frames.'
              });
              g.edges.push({ from: 'page_repl', to: 'thrashing' });
            }
          });
          delete mockDb.mapDrafts[course];
          return { ok: true, status: 'approved' };
        }
      }
      fail(404, 'HTTP_ERROR', 'Draft not found.');
    }

    if (pathname.startsWith('/concept-map/draft/') && pathname.endsWith('/reject') && method === 'POST') {
      if (me.role !== 'instructor') fail(403, 'HTTP_ERROR', 'Instructor role required.');
      const draftId = Number(pathname.split('/')[3]);
      for (const [course, d] of Object.entries(mockDb.mapDrafts || {})) {
        if (d && d.id === draftId) {
          delete mockDb.mapDrafts[course];
          return { ok: true, status: 'rejected' };
        }
      }
      fail(404, 'HTTP_ERROR', 'Draft not found.');
    }

    const err = new Error(`Unhandled mock endpoint: ${method} ${pathname}`);
    err.code = 'HTTP_ERROR';
    err.status = 404;
    throw err;
  };
})();