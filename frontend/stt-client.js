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
 *   stt.next();   // ново изделие – напр. при отваряне на диалога
 *   stt.state();  // само покажи текущото изделие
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
        let m; try { m = JSON.parse(e.data); } catch (err) { return; }
        switch (m.type) {
          case "partial": this._call('onPartial', m.text, m.seg); break;
          case "final":   this._call('onFinal', m.text, m.seg, m); break;
          case "speech":  this._call('onSpeech', m.active, m.seg); break;
          case "status":  this._call('onStatus', m); break;
          case "level":   this._call('onLevel', m.rms); break;
          case "command": this._call('onCommand', m); break;
          case "measurements": this._call('onMeasurements', m); break;
          case "error":   this._call('onError', m.message); break;
        }
      };
      ws.onclose = () => {
        this.connected = false;
        this._call('onStatus', { server: "disconnected", mic: "error", agent: "disconnected", sending: false });
        setTimeout(() => this._connect(), this._retry);
        this._retry = Math.min(this._retry * 2, 5000);
      };
      ws.onerror = () => ws.close();
    }

    _call(name) {                       // без ?. – работи и на стари браузъри (Chromium < 80)
      const fn = this.h[name];
      if (typeof fn === "function") fn.apply(null, Array.prototype.slice.call(arguments, 1));
    }

    _send(obj) { if (this.connected) this.ws.send(JSON.stringify(obj)); }
    pttDown() { this._send({ type: "ptt", pressed: true }); }
    pttUp()   { this._send({ type: "ptt", pressed: false }); }
    mute()    { this._send({ type: "mute" }); }
    unmute()  { this._send({ type: "unmute" }); }
    flush()   { this._send({ type: "flush" }); }
    state()   { this._send({ type: "state" }); }   // текущото изделие
    next()    { this._send({ type: "next" }); }    // ново изделие (ако текущото има записи)
    del()     { this._send({ type: "delete" }); }  // изтрий последния запис
    move(dir) { this._send({ type: "move", dir: dir < 0 ? -1 : 1 }); }  // маркер напред (1) / назад (-1)
    pause()   { this._send({ type: "pause" }); }   // пауза: командите не се изпълняват (микрофонът слуша за „продължи“)
    resume()  { this._send({ type: "resume" }); }  // продължи
    select(key) { this._send({ type: "select", key: key }); }        // маркер върху стойност (клик)
  }
  global.SttClient = SttClient;
})(typeof window !== "undefined" ? window : globalThis);
