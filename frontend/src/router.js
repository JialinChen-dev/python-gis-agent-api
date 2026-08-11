import { createRouter, createWebHistory } from 'vue-router'
import AiWorkflow from './workflow/AiWorkflow.vue'

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', name: 'workflow', component: AiWorkflow },
  ],
})

export default router
