// 公開展示的後端入口：Worker 只負責把請求轉給唯一的容器實例（所有訪客共用同一條模擬產線）。
import { Container, getContainer } from '@cloudflare/containers';

export class DemoBackend extends Container {
  defaultPort = 8080;
  // 沒有請求 15 分鐘後停止容器；容器磁碟不保留，下次開啟就是全新的產線。
  sleepAfter = '15m';
  // 後端不需要對外連線。
  enableInternet = false;
  pingEndpoint = 'container/health';

  constructor(ctx, env) {
    super(ctx, env);
    this.envVars = {
      PUBLIC_DEMO: '1',
      APP_ORIGIN: env.API_ORIGIN,
      PUBLIC_DEMO_ORIGINS: env.FRONTEND_ORIGINS,
      PUBLIC_DEMO_IDLE_RESET: env.IDLE_RESET_SECONDS || '600',
    };
  }
}

export default {
  async fetch(request, env) {
    return getContainer(env.DEMO_BACKEND, 'shared-line').fetch(request);
  },
};
