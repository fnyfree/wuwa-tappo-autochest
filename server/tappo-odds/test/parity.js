'use strict';
// 对拍用：读入 Python 生成的一批导出（{now, exports: [...]}），逐份校验，再把合格的合并起来，
// 结果打印成一行 JSON，交给 tests/test_server.py 和 Python 那边的 odds.check_export / merge_exports 比对。
// 另外给出带 UID 记号的贡献者名单（rules.members），Python 那边拿 odds.members 对。
// 用法：node test/parity.js 导出文件.json

const fs = require('fs');
const rules = require('../rules');

const corpus = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const results = corpus.exports.map((obj) => {
  const { clean, reason } = rules.checkExport(obj, corpus.now);
  return clean ? { ok: true, clean } : { ok: false, reason };
});
const latest = rules.pickLatest(results.filter((r) => r.ok).map((r) => r.clean));
process.stdout.write(JSON.stringify({ results, merged: rules.sumExports(latest), members: rules.members(latest) }));
