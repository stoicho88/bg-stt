/**
 * Клиент за Pi агента (ws://127.0.0.1:8765). Без зависимости.
 *
 *   const stt = new SttClient({
 *     onPartial: (text, seg) => {},      // текст в движение (може да се промени)
 *     onFinal:   (text, seg, info) => {},// окончателен текст за изречението
 *     onSpeech:  (active) => {},         // човекът говори / спря
 *     onStatus:  (status) => {},         // {server, mic, mode, sending}
 *     onLevel:   (rms) => {},            // ниво на микрофона 0..1
 *     onCommand: (cmd) => {},            // {id, label, value, unit, score, text, reason}
 *                                        // id=null → невалидна (виж reason); id="delete"/"next"
 *     onMeasurements: (st) => {},        // {garment, event, entries:[…по ред], values, diffs, complete}
 *   });
 *   stt.pttDown(); stt.pttUp();          // при MODE=ptt
 *   stt.mute(); stt.unmute(); stt.flush();
 */
(function (global) {
  class SttClient {
    constructor(opts = {}) {
      this.url = opts.url || "ws://127.0.0.1:8765";
      this.h = opts;
      this.ws = null;
      this.connected = false;
      this._retry = 500;
      this._connect();
    }

    _connect() {
      const ws = new WebSocket(this.url);
      this.ws = ws;
      ws.onopen = () => { this.connected = true; this._retry = 500; };
      ws.onmessage = (e) => {
        let m; try { m = JSON.parse(e.data); } catch { return; }
        switch (m.type) {
          case "partial": this.h.onPartial?.(m.text, m.seg); break;
          case "final":   this.h.onFinal?.(m.text, m.seg, m); break;
          case "speech":  this.h.onSpeech?.(m.active, m.seg); break;
          case "status":  this.h.onStatus?.(m); break;
          case "level":   this.h.onLevel?.(m.rms); break;
          case "command": this.h.onCommand?.(m); break;
          case "measurements": this.h.onMeasurements?.(m); break;
          case "error":   this.h.onError?.(m.message); break;
        }
      };
      ws.onclose = () => {
        this.connected = false;
        this.h.onStatus?.({ server: "disconnected", mic: "error", agent: "disconnected", sending: false });
        setTimeout(() => this._connect(), this._retry);
        this._retry = Math.min(this._retry * 2, 5000);
      };
      ws.onerror = () => ws.close();
    }

    _send(obj) { if (this.connected) this.ws.send(JSON.stringify(obj)); }
    pttDown() { this._send({ type: "ptt", pressed: true }); }
    pttUp()   { this._send({ type: "ptt", pressed: false }); }
    mute()    { this._send({ type: "mute" }); }
    unmute()  { this._send({ type: "unmute" }); }
    flush()   { this._send({ type: "flush" }); }
  }
  global.SttClient = SttClient;
})(typeof window !== "undefined" ? window : globalThis);
