// Steady background traffic: RATE requests/second (default 20) through the gateway.
// 70% create an order (30% of those with a coupon), 30% read a recently created order.
import http from 'k6/http';

const BASE = __ENV.BASE_URL || 'http://localhost:8090';
const RATE = parseInt(__ENV.RATE || '20', 10);

export const options = {
  scenarios: {
    steady: {
      // Fixed arrival rate: a slow system does NOT slow the load down (like real users).
      executor: 'constant-arrival-rate',
      rate: RATE,
      timeUnit: '1s',
      duration: '72h',
      preAllocatedVUs: 20,
      maxVUs: 300,
    },
  },
};

const recentIds = [];

export default function () {
  if (Math.random() < 0.7 || recentIds.length === 0) {
    const body = {
      customerId: 1 + Math.floor(Math.random() * 5000),
      amount: (5 + Math.random() * 195).toFixed(2),
      couponCode: Math.random() < 0.3 ? 'SAVE10' : null,
    };
    const res = http.post(`${BASE}/api/orders`, JSON.stringify(body), {
      headers: { 'Content-Type': 'application/json' },
      timeout: '15s',
      tags: { name: 'POST /api/orders' },
    });
    if (res.status === 201) {
      recentIds.push(res.json('id'));
      if (recentIds.length > 100) recentIds.shift();
    }
  } else {
    const id = recentIds[Math.floor(Math.random() * recentIds.length)];
    http.get(`${BASE}/api/orders/${id}`, { timeout: '15s', tags: { name: 'GET /api/orders/{id}' } });
  }
}
