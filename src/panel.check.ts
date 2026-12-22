// `orca plugin check` renders the panel once per scenario, each with the worker on a fresh
// host. 「live」读的是本机任务中心服务此刻的看板，所以它画的就是浏览器页的那一份。
import { defineCheck } from 'orca/testing'

export default defineCheck({
  live: {},
})
