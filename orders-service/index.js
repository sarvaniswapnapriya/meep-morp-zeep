const express = require("express");
const redis = require("redis");

const app = express();
app.use(express.json());

// Redis hostname — intentionally misconfigured (redis-prd instead of redis)
const REDIS_HOST = process.env.REDIS_HOST || "redis-prd";
const REDIS_PORT = process.env.REDIS_PORT || 6379;
const PORT = process.env.PORT || 3000;

let redisConnected = false;
let connectionAttempts = 0;

const redisClient = redis.createClient({
  socket: {
    host: REDIS_HOST,
    port: REDIS_PORT,
    connectTimeout: 5000,
    reconnectStrategy: (retries) => {
      connectionAttempts++;
      console.error(
        `[orders-service] Redis connection attempt ${retries} failed. Host: ${REDIS_HOST}:${REDIS_PORT}`
      );
      if (retries > 10) {
        console.error(
          `[orders-service] FATAL: Cannot connect to Redis at ${REDIS_HOST}:${REDIS_PORT}. Giving up.`
        );
        return new Error("Max retries exceeded");
      }
      return Math.min(retries * 500, 5000);
    },
  },
});

redisClient.on("connect", () => {
  redisConnected = true;
  console.log(
    `[orders-service] Connected to Redis at ${REDIS_HOST}:${REDIS_PORT}`
  );
});

redisClient.on("error", (err) => {
  redisConnected = false;
  console.error(
    `[orders-service] Redis error: ${err.message} | host=${REDIS_HOST} port=${REDIS_PORT}`
  );
});

redisClient.connect().catch((err) => {
  console.error(
    `[orders-service] Failed to initiate Redis connection: ${err.message}`
  );
});

// Health check
app.get("/health", (req, res) => {
  if (!redisConnected) {
    return res.status(503).json({
      status: "unhealthy",
      redis: "disconnected",
      host: REDIS_HOST,
      port: REDIS_PORT,
      connectionAttempts,
      message: `Cannot reach Redis at ${REDIS_HOST}:${REDIS_PORT}`,
    });
  }
  res.json({ status: "healthy", redis: "connected" });
});

// Readiness probe
app.get("/ready", (req, res) => {
  if (!redisConnected) {
    return res.status(503).json({ ready: false, reason: "redis_unavailable" });
  }
  res.json({ ready: true });
});

// Orders API
app.post("/orders", async (req, res) => {
  if (!redisConnected) {
    return res.status(503).json({
      error: "Service unavailable: cannot connect to Redis",
      detail: `Redis host unreachable: ${REDIS_HOST}:${REDIS_PORT}`,
    });
  }

  const order = {
    id: `ORD-${Date.now()}`,
    ...req.body,
    createdAt: new Date().toISOString(),
  };

  try {
    await redisClient.set(`order:${order.id}`, JSON.stringify(order));
    res.status(201).json(order);
  } catch (err) {
    res.status(500).json({ error: "Failed to persist order", detail: err.message });
  }
});

app.get("/orders/:id", async (req, res) => {
  if (!redisConnected) {
    return res.status(503).json({ error: "Service unavailable" });
  }

  try {
    const data = await redisClient.get(`order:${req.params.id}`);
    if (!data) return res.status(404).json({ error: "Order not found" });
    res.json(JSON.parse(data));
  } catch (err) {
    res.status(500).json({ error: err.message });
  }
});

app.listen(PORT, () => {
  console.log(`[orders-service] Listening on port ${PORT}`);
  console.log(
    `[orders-service] Configured Redis host: ${REDIS_HOST}:${REDIS_PORT}`
  );
});
