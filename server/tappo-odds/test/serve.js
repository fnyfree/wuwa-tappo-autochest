'use strict';
// 在本机把 tappo-odds 跑起来：不连云开发（数据库是内存版，关掉就清空），把 HTTP 请求转成
// HTTP 访问服务交给云函数的那种事件格式。用来本地试运行和端到端测试：
//   node test/serve.js 8787
//   python tappo.py community --to http://127.0.0.1:8787/tappo-odds
// 端口写 0 的话随便挑一个空闲端口。只监听本机回环地址。环境变量 ADMIN_KEY 可以设管理密钥。

const http = require('http');
const app = require('../index');

const port = Number(process.argv[2]) || 0;
const memory = new Map();
const sorted = () => [...memory.values()].sort((a, b) => (a._id < b._id ? -1 : a._id > b._id ? 1 : 0));
const store = app.makeStore({
  get: async (id) => memory.get(String(id)) || null,
  put: async (doc) => { memory.set(String(doc._id), doc); },
  // 和 test/run.js 的 memoryRaw 同一语义：比较+写入之间没有 await（原子条件写）
  putIfNewer: async (doc, isNewerOrEqual) => {
    const old = memory.get(String(doc._id));
    if (old && !isNewerOrEqual(doc, old)) return false;
    memory.set(String(doc._id), doc);
    return true;
  },
  remove: async (id) => (memory.delete(String(id)) ? 1 : 0),
  list: async (skip, limit) => sorted().slice(skip, skip + limit),
  listAfter: async (after, limit) => sorted().filter((d) => d._id > String(after)).slice(0, limit),
});

const server = http.createServer(async (req, res) => {
  const chunks = [];
  for await (const part of req) chunks.push(part);
  const url = new URL(req.url, 'http://localhost');
  const out = await app.handle({
    path: url.pathname,
    httpMethod: req.method,
    headers: req.headers,
    queryStringParameters: Object.fromEntries(url.searchParams),
    body: Buffer.concat(chunks).toString('utf8'),
    isBase64Encoded: false,
  }, store);
  res.writeHead(out.statusCode, out.headers);
  res.end(out.body || '');
});
server.listen(port, '127.0.0.1', () => {
  console.log('PORT=' + server.address().port);
});
