// F16 Slide-over Trace Inspector Drawer Component
import { computed } from "vue";
import { state, closeTraceDrawer } from "../store.js";

export default {
  name: "TraceDrawer",
  setup() {
    const rec = computed(() => state.drawer.detail?.record || null);
    const pub = computed(() => state.drawer.detail?.public_view || null);

    function fmtJson(obj) {
      try {
        return JSON.stringify(obj, null, 2);
      } catch {
        return String(obj ?? "");
      }
    }

    return {
      state,
      rec,
      pub,
      closeTraceDrawer,
      fmtJson,
    };
  },
  template: `
    <div v-if="state.drawer.open" class="drawer-backdrop" @click.self="closeTraceDrawer">
      <aside class="trace-drawer">
        <div class="drawer-head">
          <div>
            <h3>评估过程回看（F16 / F17）</h3>
            <div class="drawer-sub mono">#{{ state.drawer.assessmentId }}</div>
          </div>
          <button class="ghost-btn" title="关闭" @click="closeTraceDrawer">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">
              <path d="M18 6L6 18M6 6l12 12"/>
            </svg>
          </button>
        </div>

        <div class="drawer-body">
          <div v-if="state.drawer.loading" style="color: var(--muted); font-size: 13.5px;">正在读取评估记录…</div>
          <div v-else-if="state.drawer.error" style="color: var(--low); font-size: 13.5px;">读取失败：{{ state.drawer.error }}</div>

          <template v-else-if="rec">
            <!-- Input & Digest -->
            <section class="trace-section">
              <div class="trace-sec-title">
                <span>输入图像与版本快照</span>
                <span class="mini-tag">{{ rec.task || 'single' }}</span>
              </div>
              <div style="font-size: 12.5px; color: var(--text-secondary); display: flex; flex-direction: column; gap: 4px;">
                <div><b>主图路径：</b><span class="mono">{{ rec.image_path }}</span> ({{ rec.width }}×{{ rec.height }}, {{ rec.image_format }})</div>
                <div><b>SHA256：</b><span class="mono" style="word-break: break-all;">{{ rec.image_sha256 }}</span></div>
                <div v-if="rec.second_image">
                  <b>对比图 B：</b><span class="mono">{{ rec.second_image.image_path }}</span> ({{ rec.second_image.width }}×{{ rec.second_image.height }})
                </div>
                <div v-if="rec.region">
                  <b>局部区域：</b><span class="mono">x={{ rec.region.x }}, y={{ rec.region.y }}, width={{ rec.region.width }}, height={{ rec.region.height }}</span>
                </div>
              </div>
            </section>

            <!-- Layer 1: Raw Model Outputs & 3-part Versions -->
            <section class="trace-section">
              <div class="trace-sec-title">
                <span>① 各能力实现原始输出与三方版本号</span>
                <span>共 {{ (rec.results || []).length }} 项</span>
              </div>

              <div v-for="r in rec.results" :key="r.capability" class="trace-cap-card">
                <div class="trace-cap-top">
                  <span class="trace-cap-name">
                    {{ r.name }} <span class="mono" style="font-weight: 400; font-size: 12px; color: var(--muted);">({{ r.capability }})</span>
                  </span>
                  <div style="display: flex; gap: 6px; align-items: center;">
                    <span v-if="r.composed" class="mini-tag">组合: {{ r.composition }}</span>
                    <span v-if="r.mock" class="mini-tag warn">Mock</span>
                    <span v-if="r.elapsed_ms != null" class="mini-tag mono">{{ r.elapsed_ms }}ms</span>
                  </div>
                </div>

                <div class="trace-versions">
                  定义 v{{ r.definition_version || '—' }} · 规程 v{{ r.procedure_version || '—' }} · 实现 <b>{{ r.implementation || '—' }}</b> v{{ r.implementation_version || '—' }}
                </div>

                <div v-if="r.status === 'ok'" style="font-size: 12.5px;">
                  <template v-if="rec.task === 'pair'">
                    换算结果：图 A = <b>{{ r.score_a }}</b>，图 B = <b>{{ r.score_b }}</b>，差值 = <b>{{ r.delta }}</b>（{{ r.winner }}）
                  </template>
                  <template v-else>
                    换算后标准分：<b>{{ r.score }}</b> / 100 {{ r.direction ? ('（' + r.direction + '）') : '' }}
                  </template>
                </div>
                <div v-else style="font-size: 12.5px; color: var(--mid);">
                  状态：{{ r.status }} — {{ r.reason }}
                </div>

                <pre v-if="r.raw_output" class="trace-json mono">{{ fmtJson(r.raw_output) }}</pre>
              </div>
            </section>

            <!-- Layer 2: Sanitized Public View fed to Brain -->
            <section class="trace-section">
              <div class="trace-sec-title">
                <span>② 传给大脑的标准脱敏视图（F4 不含原始分数）</span>
              </div>
              <pre class="trace-json mono">{{ fmtJson(pub) }}</pre>
            </section>

            <!-- Layer 3: Brain Synthesis & Non-blocking Consistency Audit -->
            <section class="trace-section">
              <div class="trace-sec-title">
                <span>③ 大脑整合报告与改写一致性核查（F8 / F16）</span>
                <span>{{ (rec.syntheses || []).length }} 条记录</span>
              </div>

              <div v-if="!(rec.syntheses && rec.syntheses.length)" style="font-size: 13px; color: var(--muted);">
                本次评估尚未关联大脑生成的文本报告（例如由命令行 <span class="mono">iqagent assess</span> 直接调用）。
              </div>

              <div v-for="(syn, idx) in rec.syntheses" :key="idx" class="syn-card">
                <div style="display: flex; justify-content: space-between; font-size: 12px; color: var(--muted); flex-wrap: wrap; gap: 6px;">
                  <span>大脑：<b>{{ syn.brain_model }}</b>（来源：{{ syn.source }}）</span>
                  <span class="mono">{{ (syn.created_at || '').replace('T', ' ') }} {{ syn.elapsed_ms ? ('· ' + syn.elapsed_ms + 'ms') : '' }}</span>
                </div>
                <div v-if="syn.user_prompt" style="font-size: 12.5px; color: var(--text-secondary);">
                  <b>用户请求：</b>{{ syn.user_prompt }}
                </div>
                <div class="syn-report">{{ syn.report_text }}</div>
                <div v-if="syn.checks && syn.checks.length" class="check-list">
                  <div v-for="(chk, cIdx) in syn.checks" :key="cIdx" class="check-item" :class="chk.level">
                    <span>{{ chk.level === 'warn' ? '⚠' : '✓' }}</span>
                    <span><b>{{ chk.item }}：</b>{{ chk.message }}</span>
                  </div>
                </div>
              </div>
            </section>
          </template>
        </div>
      </aside>
    </div>
  `,
};
