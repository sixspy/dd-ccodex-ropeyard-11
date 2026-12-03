const ViewDashboard = {
  props: ["msg"],
  emits: ["msg"],
  data() {
    return { data: null };
  },
  async mounted() {
    try {
      const r = await RopeApi.dashboard();
      this.data = r.data;
    } catch (e) {
      this.$emit("msg", e.message);
    }
  },
  methods: {
    bayPct(b) {
      const cap = Math.max(1, Number(b.capacity || 0));
      return Math.min(100, Math.round((Number(b.occupied || 0) / cap) * 100));
    },
    isFull(b) {
      return !!(b && (b.full === true || Number(b.occupied) >= Number(b.capacity)));
    },
  },
  template: `
  <div>
    <div class="panel" v-if="data">
      <h2>总览</h2>
      <p style="color:#9aadc2;white-space:pre-wrap">{{ data.blurb }}</p>
      <div class="grid" style="margin-top:12px">
        <div class="stat"><div class="k">纱锭批</div><div class="v">{{ data.lots }}</div></div>
        <div class="stat"><div class="k">已锁定批</div><div class="v">{{ data.locked_lots }}</div></div>
        <div class="stat"><div class="k">运转机次</div><div class="v">{{ data.open_runs }}</div></div>
        <div class="stat"><div class="k">已结批</div><div class="v">{{ data.closed_runs }}</div></div>
        <div class="stat"><div class="k">正式检定</div><div class="v">{{ data.formal_proofs }}</div></div>
        <div class="stat"><div class="k">影子检定</div><div class="v">{{ data.shadow_proofs }}</div></div>
        <div class="stat"><div class="k">正式发运</div><div class="v">{{ data.formal_cuts }}</div></div>
        <div class="stat"><div class="k">卷盘余长米</div><div class="v">{{ data.reel_residual_m }}</div></div>
      </div>
    </div>
    <div class="panel" v-if="data && data.bays">
      <h2>线架货位 · 占用与容量同屏（ropeyard-11 满位禁入）</h2>
      <div class="grid" style="margin-bottom:10px">
        <div class="stat"><div class="k">货位数</div><div class="v">{{ data.bay_summary.bay_count }}</div></div>
        <div class="stat"><div class="k">占用 / 容量</div><div class="v">{{ data.bay_summary.occupied }} / {{ data.bay_summary.capacity }}</div></div>
        <div class="stat"><div class="k">剩余名额</div><div class="v">{{ data.bay_summary.room }}</div></div>
        <div class="stat"><div class="k">满位货位</div><div class="v" :style="{color: data.bay_summary.full_count ? '#ff9d9d' : ''}">{{ data.bay_summary.full_count }}</div></div>
      </div>
      <div class="bay-board">
        <div v-for="b in data.bays" :key="b.id" class="bay-card" :class="{ 'bay-full': isFull(b) }">
          <div class="bay-card-head">
            <strong>{{ b.bay_code }}</strong>
            <span class="tag" :class="isFull(b) ? 'bad' : 'ok'">{{ isFull(b) ? '满位禁入' : '可入架' }}</span>
          </div>
          <div class="bay-num">{{ b.occupied }}<span class="bay-cap">/{{ b.capacity }}</span>
            <small>占用/容量 · 余 {{ b.room }}</small>
          </div>
          <div class="bay-bar"><i :style="{ width: bayPct(b) + '%' }"></i></div>
          <div class="bay-zone">{{ b.zone }}</div>
        </div>
      </div>
      <p style="color:#9aadc2;font-size:0.82rem;margin:10px 0 0">
        满位攻击下占用计数不得抬高：容量校验与正式入架落表同事务，并发争用由原子占用计数裁决令牌，败方入架关系与占用双零增，拒入留操作审计。
      </p>
    </div>
    <div class="panel" v-if="data">
      <h2>手册要点</h2>
      <table>
        <thead><tr><th>条目</th><th>说明</th></tr></thead>
        <tbody>
          <tr v-for="h in data.handbook" :key="h.title"><td>{{ h.title }}</td><td>{{ h.body }}</td></tr>
        </tbody>
      </table>
    </div>
  </div>`,
};
