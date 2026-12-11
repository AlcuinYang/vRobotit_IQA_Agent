// Rich IQA Assessment Card Component (Single / Region / Pair Comparison)
import { computed, ref } from "vue";
import { imageUrl } from "../api.js";
import { openImageInspector } from "../store.js";

const STATUS_LABELS = {
  failed: "未取得结果",
  not_applicable: "不适用",
  no_implementation: "暂无实现",
  not_mounted: "未启用",
};

function scoreTier(score) {
  if (score >= 80) return { cls: "good", label: "良好" };
  if (score >= 60) return { cls: "mid", label: "中等" };
  return { cls: "low", label: "偏低" };
}

function cleanFileName(p) {
  const raw = String(p || "").split("/").pop() || "图像";
  return raw.replace(/^[0-9a-f]{8}-/, "");
}

export default {
  name: "AssessmentCard",
  props: {
    assessment: { type: Object, required: true },
  },
  setup(props) {
    const isPair = computed(() => props.assessment.task === "pair" && Boolean(props.assessment.image_b));
    const isRegions = computed(() => props.assessment.task === "regions" && Array.isArray(props.assessment.regions));
    const isRegion = computed(() => props.assessment.task === "region" && Boolean(props.assessment.region));
    const showOverlay = ref(true);

    const fileNameA = computed(() => cleanFileName(props.assessment.image));
    const fileNameB = computed(() => cleanFileName(props.assessment.image_b));

    const overall = computed(() => {
      if (isPair.value) return null;
      return (props.assessment.results || []).find(
        (r) => String(r.capability || "").startsWith("overall.") && r.status === "ok" && r.score != null
      );
    });

    const overallTier = computed(() => (overall.value ? scoreTier(overall.value.score) : null));

    const metaSub = computed(() => {
      const shortId = String(props.assessment.assessment_id || "").slice(-6);
      if (isPair.value) {
        return `A: ${props.assessment.size || ""} · B: ${props.assessment.size_b || ""} · #${shortId}`;
      }
      if (isRegion.value) {
        const reg = props.assessment.region;
        return `原图 ${props.assessment.size || ""} · 局部 (${reg.x},${reg.y} ${reg.width}×${reg.height}) · #${shortId}`;
      }
      return `${props.assessment.size || ""} · #${shortId}`;
    });

    function openInspect(mode = null) {
      openImageInspector(props.assessment.image, {
        secondImagePath: isPair.value ? props.assessment.image_b : null,
        overlayImagePath: isRegions.value ? props.assessment.overlay_image : null,
        showOverlay: isRegions.value ? showOverlay.value : false,
        region: isRegion.value ? props.assessment.region : null,
        mode: mode || (isPair.value ? "split" : "view"),
      });
    }

    function pairVerdictText(r) {
      const d = r.delta || 0;
      const sign = d > 0 ? `+${d}` : `${d}`;
      if (r.winner === "b") return `图 B 优 (${sign})`;
      if (r.winner === "a") return `图 A 优 (${sign})`;
      return `接近 (${sign})`;
    }

    function pairVerdictClass(r) {
      if (r.winner === "b") return "win-b";
      if (r.winner === "a") return "win-a";
      return "tie";
    }

    return {
      isPair,
      isRegions,
      isRegion,
      showOverlay,
      fileNameA,
      fileNameB,
      overall,
      overallTier,
      metaSub,
      STATUS_LABELS,
      scoreTier,
      imageUrl,
      openInspect,
      openImageInspector,
      pairVerdictText,
      pairVerdictClass,
    };
  },
  template: `
    <div class="iqa-card">
      <div class="iqa-head">
        <div class="iqa-img-meta">
          <div v-if="isPair" class="iqa-thumb-pair">
            <img class="iqa-thumb" :src="imageUrl(assessment.image)" alt="图A" title="点击打开双图对比检视器" @click="openInspect('split')" />
            <span class="iqa-vs-tag">VS</span>
            <img class="iqa-thumb" :src="imageUrl(assessment.image_b)" alt="图B" title="点击打开双图对比检视器" @click="openInspect('split')" />
          </div>
          <img
            v-else
            class="iqa-thumb"
            :src="imageUrl(assessment.image)"
            alt=""
            title="点击查看直方图、100% 细节与局部选区"
            @click="openInspect('view')"
          />

          <div style="min-width: 0">
            <div class="iqa-file-row">
              <div class="iqa-file" :title="assessment.image">
                {{ isPair ? (fileNameA + ' vs ' + fileNameB) : fileNameA }}
              </div>
              <span v-if="isPair" class="task-tag">双图对比</span>
              <span v-else-if="isRegions" class="task-tag">区域级分析</span>
              <span v-else-if="isRegion" class="task-tag">局部评估</span>
            </div>
            <div class="iqa-meta-sub">{{ metaSub }}</div>
          </div>
        </div>

        <div class="iqa-head-right">
          <button class="inspect-img-btn" @click="openInspect(isPair ? 'split' : 'view')">
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <circle cx="11" cy="11" r="7"/><path d="M21 21l-4.35-4.35M11 8v6M8 11h6"/>
            </svg>
            <span>{{ isPair ? '滑块对比 & 直方图' : '画质检视 & 局部评估' }}</span>
          </button>

          <div v-if="overall && overallTier" class="iqa-overall">
            <span class="tier-pill" :class="'tier-' + overallTier.cls">{{ overallTier.label }}</span>
            <span class="iqa-overall-num">{{ overall.score }}</span>
            <span class="iqa-overall-max">/ 100</span>
          </div>
        </div>
      </div>

      <!-- Auto-Localized Multi-Region Analysis -->
      <div v-if="isRegions" class="iqa-metrics">
        <div v-if="assessment.overlay_image" class="region-preview-wrap">
          <img
            :src="imageUrl(showOverlay ? assessment.overlay_image : assessment.image)"
            :alt="showOverlay ? '区域标注图' : '原始图像'"
            class="region-preview-img"
            title="点击打开画质检视器"
            @click="openInspect('view')"
          />
          <button
            type="button"
            class="overlay-toggle-btn"
            :class="{ active: !showOverlay }"
            :title="showOverlay ? '点击隐藏语义遮罩，查看原图' : '点击恢复显示语义遮罩'"
            @click.stop="showOverlay = !showOverlay"
          >
            <svg v-if="showOverlay" width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94"/>
              <path d="M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19"/>
              <line x1="1" y1="1" x2="23" y2="23"/>
            </svg>
            <svg v-else width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/>
              <circle cx="12" cy="12" r="3"/>
            </svg>
            <span>{{ showOverlay ? '隐藏遮罩' : '显示遮罩' }}</span>
          </button>
        </div>

        <div v-if="!assessment.regions.length" style="font-size: 13px; color: var(--muted);">
          {{ assessment.summary || '未检测到明显的过曝或欠曝集中区域。' }}
        </div>
        <div v-if="assessment.note" style="font-size: 12px; color: var(--muted); line-height: 1.5;">注：{{ assessment.note }}</div>

        <div
          v-for="reg in assessment.regions"
          :key="reg.id"
          style="padding: 10px 12px; border-radius: 12px; background: var(--surface-subtle); border: 1px solid var(--border); display: flex; flex-direction: column; gap: 6px;"
        >
          <div style="display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap;">
            <div style="display: flex; align-items: center; gap: 7px;">
              <span class="task-tag">{{ reg.id }}</span>
              <strong style="font-size: 13.5px;">{{ reg.label }}</strong>
            </div>
            <span class="mono" style="font-size: 11.5px; color: var(--muted);">
              占比 {{ reg.area_pct }}% · {{ reg.bbox.width }}×{{ reg.bbox.height }}
            </span>
          </div>
          <div v-if="reg.scope_note" style="font-size: 12px; color: var(--muted); line-height: 1.5;">{{ reg.scope_note }}</div>
          <div v-for="r in reg.results" :key="r.capability" class="metric-row">
            <div class="metric-label">
              <span class="metric-name">{{ r.name }}</span>
              <span v-if="r.direction" class="metric-dir">{{ r.direction }}</span>
            </div>
            <template v-if="r.status === 'ok' && r.score != null">
              <div class="metric-bar-wrap">
                <div class="metric-bar" :class="'bar-' + scoreTier(r.score).cls" :style="{ width: Math.max(2, Math.min(100, r.score)) + '%' }"></div>
              </div>
              <div class="metric-score">{{ r.score }}</div>
            </template>
            <div v-else class="metric-status">
              <span>{{ r.reason || '' }}</span>
              <span class="status-tag">{{ STATUS_LABELS[r.status] || r.status }}</span>
            </div>
          </div>
        </div>
      </div>

      <!-- Pair Comparison Metrics -->
      <div v-else-if="isPair" class="iqa-metrics">
        <div v-for="r in assessment.results" :key="r.capability" class="pair-row">
          <div class="metric-label">
            <span class="metric-name">{{ r.name }}</span>
          </div>

          <template v-if="r.status === 'ok'">
            <div class="pair-side">
              <div class="pair-side-head">
                <span class="pair-side-tag">图 A {{ r.direction_a ? ('· ' + r.direction_a) : '' }}</span>
                <span class="pair-side-val">{{ r.score_a }}</span>
              </div>
              <div class="metric-bar-wrap">
                <div class="metric-bar" :class="'bar-' + scoreTier(r.score_a).cls" :style="{ width: Math.max(2, Math.min(100, r.score_a)) + '%' }"></div>
              </div>
            </div>

            <div class="pair-side">
              <div class="pair-side-head">
                <span class="pair-side-tag">图 B {{ r.direction_b ? ('· ' + r.direction_b) : '' }}</span>
                <span class="pair-side-val">{{ r.score_b }}</span>
              </div>
              <div class="metric-bar-wrap">
                <div class="metric-bar" :class="'bar-' + scoreTier(r.score_b).cls" :style="{ width: Math.max(2, Math.min(100, r.score_b)) + '%' }"></div>
              </div>
            </div>

            <div class="pair-verdict" :class="pairVerdictClass(r)">
              {{ pairVerdictText(r) }}
            </div>
          </template>

          <div v-else class="metric-status" style="grid-column: 2 / 5">
            <span>{{ r.reason || '' }}</span>
            <span class="status-tag">{{ STATUS_LABELS[r.status] || r.status }}</span>
          </div>
        </div>
      </div>

      <!-- Single / Region Metrics -->
      <div v-else class="iqa-metrics">
        <div v-for="r in assessment.results" :key="r.capability" class="metric-row">
          <div class="metric-label">
            <span class="metric-name">{{ r.name }}</span>
            <span v-if="r.direction" class="metric-dir">{{ r.direction }}</span>
          </div>

          <template v-if="r.status === 'ok' && r.score != null">
            <div class="metric-bar-wrap">
              <div
                class="metric-bar"
                :class="'bar-' + scoreTier(r.score).cls"
                :style="{ width: Math.max(2, Math.min(100, r.score)) + '%' }"
              ></div>
            </div>
            <div class="metric-score">{{ r.score }}</div>
          </template>

          <div v-else class="metric-status" :title="r.reason || ''">
            <span>{{ r.reason || '' }}</span>
            <span class="status-tag">{{ STATUS_LABELS[r.status] || r.status }}</span>
          </div>
        </div>
      </div>

      <div v-if="assessment.note" class="iqa-note">
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">
          <circle cx="12" cy="12" r="9"/><path d="M12 8v4M12 16h.01"/>
        </svg>
        <span>{{ assessment.note }}</span>
      </div>
    </div>
  `,
};
