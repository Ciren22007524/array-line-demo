/** Worker 與強一致登入狀態；沒有對外的 Durable Object 管理端點。 */
import { DurableObject } from 'cloudflare:workers';
import { createApp } from './app.js';

export class AuthState extends DurableObject {
  async put(value) {
    await this.ctx.storage.put('record', value);
    await this.ctx.storage.setAlarm(value.expires * 1000);
  }

  async read() {
    const value = await this.ctx.storage.get('record');
    return value && value.expires > Date.now() / 1000 ? value : null;
  }

  async take() {
    return this.ctx.storage.transaction(async (transaction) => {
      const value = await transaction.get('record');
      await transaction.delete('record');
      return value && value.expires > Date.now() / 1000 ? value : null;
    });
  }

  async remove() {
    await this.ctx.storage.deleteAll();
  }
  async alarm() {
    await this.ctx.storage.deleteAll();
  }
}

const app = createApp();
export default {
  fetch(request, env) {
    return app(request, env, (key) => env.AUTH_STATE.get(env.AUTH_STATE.idFromName(key)));
  },
};
