// Featured Models & Routing Matrix View
import { computed } from "vue";
import { state, mountedModelCount, toggleModelMount } from "../store.js";
import { capGlyphSvg } from "../icons.js";

export default {
  name: "ModelsView",
  setup() {
    const cards = computed(() => (state.capData.cards || []).filter(c => !c.mock || state.info.mode === "offline"));
    const capabilities = computed(() => state.capData.capabilities || []);

    function cleanEngineName(ev) {
      if (!ev || !ev.name) return "—";
      return ev.name.replace(/^基础实现[：:]\s*/, "");
    }

    return {
      state,
      cards,
      capabilities,
      mountedModelCount,
      capGlyphSvg,
      toggleModelMount,
      cleanEngineName,
    };
  },
  template: `
    <main class="view-pane scroll-view">
      <div class="page-wrap">
        <div class="page-head">
          <div>
            <h2>特色模型</h2>
            <p>实验室自研模型（推荐以远程 HTTP API 接入）；停用后自动回退至多模态或算法基础实现</p>
          </div>
          <div class="counter-pill">
            已生效 <b>{{ mountedModelCount }}</b> / {{ cards.length }}
          </div>
        </div>

        <div v-if="cards.length" class="card-grid">
          <div v-for="c in cards" :key="c.id" class="m-card" :class="{ on: c.mounted }">
            <div class="m-top">
              <div class="m-glyph" v-html="capGlyphSvg(c.capability)"></div>
              <div class="m-title-wrap">
                <div class="m-title">{{ c.name }}</div>
                <div class="m-meta">
                  <span class="mini-tag">{{ c.capability_name }}</span>
                  <span>v{{ c.version }}</span>
                  <span v-if="c.mock" class="mini-tag warn">示例 Mock</span>
                </div>
              </div>
              <button
                v-if="!state.guest"
                class="switch"
                :class="{ on: c.mounted }"
                role="switch"
                :aria-checked="c.mounted"
                :title="c.mounted ? '点击停用并回退基础实现' : '点击启用该模型'"
                @click="toggleModelMount(c.id, !c.mounted)"
              ></button>
            </div>

            <div class="m-desc" :title="c.description">{{ c.description }}</div>

            <div v-if="c.overridden_by" class="m-override-tip">
              当前默认由真实底座「{{ c.overridden_by }}」优先接管；打开右上角开关可强制试用此示例卡片。
            </div>

            <div class="m-foot">
              <span class="m-source" :title="c.source || c.author || ''">{{ c.author || c.source || '实验室模型' }}</span>
              <span class="m-state" :class="{ on: c.mounted }">
                <i></i>{{ c.mounted ? '生效中' : '未启用' }}
              </span>
            </div>
          </div>
        </div>
        <div v-else style="color: var(--muted); font-size: 13.5px;">暂未接入特色模型</div>

        <div class="cap-strip-title">当前实际评估路由</div>
        <div class="cap-strip">
          <div v-for="cap in capabilities" :key="cap.id" class="cap-item">
            <div class="cap-item-head">
              <span>{{ cap.name }}</span>
              <span class="cap-badge" :class="{ lab: cap.evaluated_by && cap.evaluated_by.is_card }">
                {{ !cap.evaluated_by ? '暂无实现' : (cap.evaluated_by.is_card ? '特色模型' : '基础实现') }}
              </span>
            </div>
            <div class="cap-engine" :title="cap.evaluated_by ? cap.evaluated_by.name : ''">
              {{ cleanEngineName(cap.evaluated_by) }}
            </div>
          </div>
        </div>
      </div>
    </main>
  `,
};
