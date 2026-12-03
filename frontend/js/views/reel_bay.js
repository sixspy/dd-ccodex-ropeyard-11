const ViewReelBay = {
  emits: ["msg"],
  data() {
    return {
      items: [],
      inv: null,
      bays: [],
      form: { reel_code: "", run_id: null, length_m: 1000, diameter_mm: 16, require_closed: true },
      bayForm: { reel_id: null, bay_code: "" },
      runs: [],
    };
  },
  async mounted() {
    await this.reload();
  },
  methods: {
    async reload() {
      try {
        const r = await RopeApi.reels();
        this.items = r.items || [];
        this.inv = r.inventory;
        this.bays = (await RopeApi.bays()).items || [];
        this.runs = (await RopeApi.twistRuns()).items || [];
      } catch (e) {
        this.$emit("msg", e.message);
      }
    },
    isFull(b) {
      // 以同一套 occupied/capacity 真值派生满位；后端 full 字段为权威口径
      return !!(b && (b.full === true || Number(b.occupied) >= Number(b.capacity)));
    },
    bayRoom(b) {
      return b && Number.isFinite(Number(b.room))
        ? Number(b.room)
        : Math.max(0, Number(b.capacity || 0) - Number(b.occupied || 0));
    },
    bayPct(b) {
      const cap = Math.max(1, Number(b.capacity || 0));
      return Math.min(100, Math.round((Number(b.occupied || 0) / cap) * 100));
    },
    async create() {
      try {
        await RopeApi.createReel({
          reel_code: this.form.reel_code,
          run_id: Number(this.form.run_id),
          length_m: Number(this.form.length_m),
          diameter_mm: Number(this.form.diameter_mm),
          require_closed: !!this.form.require_closed,
        });
        this.$emit("msg", "卷盘已建");
        await this.reload();
      } catch (e) {
        this.$emit("msg", e.message);
      }
    },
    async assign() {
      // 前端满位预检：满位货位不得作为可入架项提交（服务端原子事务仍是最终裁决）
      const bay = this.bays.find((b) => b.bay_code === this.bayForm.bay_code);
      if (!this.bayForm.bay_code) {
        this.$emit("msg", "请选择线架货位");
        return;
      }
      if (this.isFull(bay)) {
        this.$emit(
          "msg",
          `货位 ${bay.bay_code} 已满（占用 ${bay.occupied}/${bay.capacity}），满位禁入卷盘，请求已拦截`,
        );
        return;
      }
      try {
        await RopeApi.assignBay(Number(this.bayForm.reel_id), this.bayForm.bay_code);
        this.$emit("msg", `已入架：${this.bayForm.bay_code}（占用计数已同事务加一）`);
        this.bayForm.reel_id = null;
        this.bayForm.bay_code = "";
        await this.reload();
      } catch (e) {
        // 后端 400（满位/争用败方）在此显式浮出，满位入架绝不静默成功
        this.$emit("msg", e.message);
        await this.reload();
      }
    },
  },
  template: `
  <div>
    <div class="panel" v-if="inv">
      <h2>卷盘仓</h2>
      <div class="grid">
        <div class="stat"><div class="k">卷数</div><div class="v">{{ inv.count }}</div></div>
        <div class="stat"><div class="k">余长合计</div><div class="v">{{ inv.total_residual_m }}</div></div>
      </div>
      <div class="row" style="margin-top:10px">
        <label>卷盘号<input v-model="form.reel_code"/></label>
        <label>机次
          <select v-model="form.run_id">
            <option :value="null">选择</option>
            <option v-for="r in runs" :key="r.id" :value="r.id">{{ r.run_code }}{{ r.closed?'·已结':'·未结' }}</option>
          </select>
        </label>
        <label>长度米<input type="number" v-model.number="form.length_m"/></label>
        <label>直径mm<input type="number" v-model.number="form.diameter_mm"/></label>
        <label>须结批<select v-model="form.require_closed"><option :value="true">是</option><option :value="false">否</option></select></label>
        <button class="btn" @click="create">建卷</button>
      </div>
      <table>
        <thead><tr><th>卷盘</th><th>机次</th><th>长度</th><th>余长</th><th>状态</th><th>货位</th></tr></thead>
        <tbody>
          <tr v-for="r in items" :key="r.id">
            <td>{{ r.reel_code }}</td><td>{{ r.run_id }}</td><td>{{ r.length_m }}</td>
            <td>{{ r.residual_m }}</td><td>{{ r.status }}</td>
            <td><span v-if="r.rack_bay" class="tag ok">{{ r.rack_bay }}</span><span v-else style="color:var(--muted)">未入架</span></td>
          </tr>
        </tbody>
      </table>
    </div>

    <div class="panel">
      <h2>线架货位 · 占用与容量同屏</h2>
      <p class="bay-rule">铁律：占用达到容量即为<b class="bay-full-text">满位禁入</b>；容量校验与正式入架落表、占用计数同一事务，并发抢位由原子计数裁决，败方零增；拒入写审计。</p>
      <div class="bay-board">
        <div v-for="b in bays" :key="b.id" class="bay-card" :class="{ 'bay-full': isFull(b) }">
          <div class="bay-card-head">
            <strong>{{ b.bay_code }}</strong>
            <span class="tag" :class="isFull(b) ? 'bad' : 'ok'">{{ isFull(b) ? '满位禁入' : '可入架' }}</span>
          </div>
          <div class="bay-num">{{ b.occupied }}<span class="bay-cap">/{{ b.capacity }}</span>
            <small>占用/容量 · 余 {{ bayRoom(b) }}</small>
          </div>
          <div class="bay-bar"><i :style="{ width: bayPct(b) + '%' }"></i></div>
          <div class="bay-zone">{{ b.zone }}<template v-if="b.note"> · {{ b.note }}</template></div>
        </div>
      </div>
    </div>

    <div class="panel">
      <h2>入线架</h2>
      <div class="row">
        <label>卷盘
          <select v-model="bayForm.reel_id">
            <option :value="null">选择</option>
            <option v-for="r in items" :key="r.id" :value="r.id">{{ r.reel_code }}<template v-if="r.rack_bay">（现位 {{ r.rack_bay }}）</template></option>
          </select>
        </label>
        <label>货位（满位已禁用）
          <select v-model="bayForm.bay_code">
            <option value="">选择</option>
            <option
              v-for="b in bays"
              :key="b.id"
              :value="b.bay_code"
              :disabled="isFull(b) || b.full === true"
            >{{ b.bay_code }} · {{ b.occupied }}/{{ b.capacity }}{{ isFull(b) ? ' · 已满禁入' : ' · 余' + bayRoom(b) }}</option>
          </select>
        </label>
        <button class="btn" @click="assign">入架</button>
      </div>
      <p class="bay-hint">满位货位在下拉中不可选；若并发抢最后一个空位，服务端原子裁决，败方收到 400 且占用与入架关系零增。</p>
    </div>
  </div>`,
};
