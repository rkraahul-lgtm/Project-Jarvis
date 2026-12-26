/* Added by Jarvis: turns and zooms the globe from the hand control in the framing page. No picture reaches this page. */
(() => {
  if (new URLSearchParams(location.search).get('embed') !== '1') return;
  let x = 0, y = 0, z = 0, light = false;
  const lighter = (on) => {
    const v = window.__godsEyeView?.viewer;
    if (!v || on === light) return;
    light = on;
    if (!on) v.targetFrameRate = 60;
    v.resolutionScale = on ? 0.5 : 1;
  };
  // the pilot's view: God's Eye View's own cockpit, on the nearest plane. The planes need some seconds to arrive.
  let turn = 0;
  const cockpit = async ({ on }) => {
    const mine = ++turn, s = window.__godsEyeView?.styleManager;
    if (!s) return;
    if (!on) { try { if ((await s.controlCockpit('status')).state?.active) await s.controlCockpit('exit'); } catch {} return; }
    let r = null;
    for (let i = 0; i < 30 && mine === turn; i++) {
      await new Promise((done) => setTimeout(done, 1500));
      if (mine !== turn) return;
      try { r = await s.controlCockpit('enter', { targetLayer: 'flights' }); } catch (error) { r = { ok: false, error: String(error) }; }
      if (r?.ok) break;
    }
    if (mine === turn) parent.postMessage({ type: 'jarvis:cockpit', ok: !!r?.ok, error: r?.error || '', state: JSON.stringify(r?.state || {}).slice(0, 600) }, e0);
  };
  let e0 = '*';
  addEventListener('message', (e) => {
    if (e.source !== parent) return;
    e0 = e.origin;
    if (e.data?.type === 'jarvis:cockpit') { cockpit(e.data); return; }
    if (e.data?.type === 'jarvis:light') { lighter(!!e.data.on); return; }
    if (e.data?.type !== 'jarvis:hand') return;
    const n = (v, m) => Math.max(-m, Math.min(m, Number(v) || 0));
    x += n(e.data.dx, 0.5); y += n(e.data.dy, 0.5); z += n(e.data.zoom, 2.5);
  });
  let last = 0;
  let tick = 0;
  const step = (now) => {
    // the app sets its own frame rate; ask again for a low one while the hand works
    if (light && tick++ % 20 === 0) window.__godsEyeView.viewer.targetFrameRate = 20;
    const k = 1 - Math.exp(-Math.min(0.1, (now - last) / 1000) * 14);
    last = now;
    const c = window.__godsEyeView?.viewer?.camera;
    if (c && Math.abs(x) + Math.abs(y) + Math.abs(z) > 1e-5) {
      const m = Math.max(200, c.positionCartographic.height), wide = Math.min(1.6, (m / 6371000) * 1.6);
      if (x) c.rotateRight(-x * k * wide);
      if (y) c.rotateUp(-y * k * wide * 0.6);
      if (z > 0) c.zoomIn(m * (1 - Math.exp(-z * k)));
      if (z < 0 && m < 2.5e7) c.zoomOut(m * (Math.exp(-z * k) - 1));
      x -= x * k; y -= y * k; z -= z * k;
    }
    requestAnimationFrame(step);
  };
  requestAnimationFrame(step);
})();
