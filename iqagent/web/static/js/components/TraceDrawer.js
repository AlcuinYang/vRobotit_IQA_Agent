// 评估记录详情抽屉：先给用户看渲染好的结果（评分卡 + 报告），技术细节折叠在最后供实验室排查（F16 / F17）
import { computed } from "vue";
import { state, closeTraceDrawer } from "../store.js";
import { renderMarkdown, cleanAssistantProse } from "../markdown.js";
import AssessmentCard from "./AssessmentCard.js";

const TASK_LABELS = { single: "单图评价", region: "局部评价", pair: "双图对比" };
const STATUS_LABELS = {
  ok: "完成",
  failed: "未取得结果",
  not_applicable: "不适用",
  no_implementation: "暂无实现",
  not_mounted: "未挂载",
};
const SOURCE_LABELS = { agent: "对话", export_report: "导出报告", web_export: "网页导出" };

export default {
  name: "TraceDrawer",
  components: { AssessmentCard },
  setup() {
    const rec = computed(() => state.drawer.detail?.record || null);
    const pub = computed(() => state.drawer.detail?.public_view || null);

    // 最新的一份报告放在最前面，更早的折叠起来
    const syntheses = computed(() => [...(rec.value?.syntheses || [])].reverse());
    const latest = computed(() => syntheses.value[0] || null);
    const earlier = computed(() => syntheses.value.slice(1));
    const warnings = computed(() => (latest.value?.checks || []).filter((c) => c.level === "warn"));

    function reportHtml(text) {
      return renderMarkdown(cleanAssistantProse(text, true));
    }

    function formatTime(iso) {
      return String(iso || "").replace("T", " ");
    }

    function rawJson(obj) {
      try {
        return JSON.stringify(obj, null, 2);
      } catch {
        return String(obj ?? "");
      }
    }

    return {
      state, rec, pub, latest, earlier, warnings,
      TASK_LABELS, STATUS_LABELS, SOURCE_LABELS,
      closeTraceDrawer, reportHtml, formatTime, rawJson,
    };
  },
  template: `
    <div v-if="state.drawer.open" class="drawer-backdrop" @click.self="closeTraceDrawer">
      <aside class="trace-drawer">
        <div class="drawer-head">
          <div>
            <h3>评估记录</h3>
            <div class="drawer-sub" v-if="rec">
              {{ formatTime(rec.created_at) }} · {{ TASK_LABELS[rec.task] || rec.task }}
            </div>
          </div>
          <button class="ghost-btn" title="关闭" @click="closeTraceDrawer">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">
              <path d="M18 6L6 18M6 6l12 12"/>
            </svg>
          </button>
        </div>

        <div class="drawer-body">
          <div v-if="state.drawer.loading" class="record-hint">正在读取评估记录…</div>
          <div v-else-if="state.drawer.error" class="record-hint error">读取失败：{{ state.drawer.error }}</div>

          <template v-else-if="rec && pub">
            <!-- 评估结果：和对话里的评分卡一样 -->
            <AssessmentCard :assessment="pub" />

            <!-- 报告 -->
            <section class="trace-section">
              <div class="trace-sec-title"><span>评估报告</span></div>
              <template v-if="latest">
                <div v-if="latest.user_prompt" class="record-prompt">用户的问题：{{ latest.user_prompt }}</div>
                <div class="prose" v-html="reportHtml(latest.report_text)"></div>
              </template>
              <div v-else class="record-hint">这次评估没有生成文字报告（例如在命令行里直接评估）。</div>
            </section>

            <!-- 报告和评分对不上的地方（自动核查，仅作提示） -->
            <section v-if="warnings.length" class="trace-section">
              <div class="trace-sec-title"><span>需要留意</span><span>{{ warnings.length }} 处</span></div>
              <div class="check-list">
                <div v-for="(chk, i) in warnings" :key="i" class="check-item warn">
                  <span>⚠</span><span><b>{{ chk.item }}：</b>{{ chk.message }}</span>
                </div>
              </div>
            </section>

            <!-- 更早的报告 -->
            <details v-if="earlier.length" class="record-details">
              <summary>更早的报告（{{ earlier.length }} 份）</summary>
              <div v-for="(syn, i) in earlier" :key="i" class="syn-card">
                <div class="record-meta">{{ formatTime(syn.created_at) }} · {{ SOURCE_LABELS[syn.source] || syn.source }}</div>
                <div class="prose" v-html="reportHtml(syn.report_text)"></div>
              </div>
            </details>

            <!-- 技术细节：默认折叠，给实验室成员排查用 -->
            <details class="record-details">
              <summary>技术细节（供实验室排查）</summary>

              <table class="record-table">
                <tr><th>项目</th><th>状态</th><th>实现</th><th>版本（定义 / 规程 / 实现）</th><th>耗时</th></tr>
                <tr v-for="r in rec.results" :key="r.capability">
                  <td>{{ r.name }}<span v-if="r.composed" class="mini-tag">组合</span></td>
                  <td>{{ STATUS_LABELS[r.status] || r.status }}<span v-if="r.mock" class="mini-tag warn">mock</span></td>
                  <td class="mono">{{ r.implementation || '—' }}</td>
                  <td class="mono">{{ r.definition_version || '—' }} / {{ r.procedure_version || '—' }} / {{ r.implementation_version || '—' }}</td>
                  <td class="mono">{{ r.elapsed_ms != null ? r.elapsed_ms + ' ms' : '—' }}</td>
                </tr>
              </table>

              <div class="record-meta">
                图片：<span class="mono">{{ rec.image_path }}</span>（{{ rec.width }}×{{ rec.height }}，{{ rec.image_format }}）<br>
                <template v-if="rec.second_image">图 B：<span class="mono">{{ rec.second_image.image_path }}</span><br></template>
                SHA256：<span class="mono">{{ rec.image_sha256 }}</span><br>
                评估编号：<span class="mono">{{ rec.id }}</span>
                <template v-if="latest"><br>写报告的大脑：{{ latest.brain_model }}</template>
              </div>

              <details class="record-details nested">
                <summary>模型原始输出</summary>
                <div v-for="r in rec.results" :key="r.capability">
                  <div class="record-meta"><b>{{ r.name }}</b></div>
                  <pre class="trace-json mono">{{ r.raw_output ? rawJson(r.raw_output) : (r.reason || '无') }}</pre>
                </div>
              </details>
            </details>
          </template>
        </div>
      </aside>
    </div>
  `,
};
