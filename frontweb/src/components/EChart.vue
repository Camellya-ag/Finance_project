<script setup>
// 通用 ECharts 容器：按需引入 echarts/core，只注册对话结果用到的饼图、柱状图和组件。
// 挂载时初始化，容器尺寸变化时 resize，option 变化时整体替换，卸载时 dispose。
import { ref, watch, onMounted, onBeforeUnmount } from 'vue'
import * as echarts from 'echarts/core'
import { PieChart, BarChart } from 'echarts/charts'
import { TooltipComponent, LegendComponent, GridComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'

echarts.use([PieChart, BarChart, TooltipComponent, LegendComponent, GridComponent, CanvasRenderer])

// 品牌色：藏青与金色交替，深浅拉开，保证相邻扇区可分辨
const PALETTE = ['#122444', '#c9a84c', '#3d5f94', '#e3cb82', '#7189b3', '#8a6b1f', '#a9b8d1', '#5a4a1f']

const props = defineProps({
  option: { type: Object, required: true },
  height: { type: [Number, String], default: 240 },
})

const el = ref(null)
let chart = null
let observer = null

function render() {
  chart?.setOption({
    color: PALETTE,
    textStyle: { fontFamily: 'Inter, -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif' },
    ...props.option,
  }, true)
}

onMounted(() => {
  chart = echarts.init(el.value)
  render()
  observer = new ResizeObserver(() => chart?.resize())
  observer.observe(el.value)
})

watch(() => props.option, render, { deep: true })

onBeforeUnmount(() => {
  observer?.disconnect()
  chart?.dispose()
  chart = null
})
</script>

<template>
  <div ref="el" class="echart" :style="{ height: typeof height === 'number' ? height + 'px' : height }" />
</template>

<style scoped>
.echart { width: 100%; min-width: 0; }
</style>
