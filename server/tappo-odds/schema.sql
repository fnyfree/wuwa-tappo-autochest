-- tappo-odds 用的表（鸣潮 Tappo 自动开箱工具「社区总概率」的服务端）。每个贡献者一行：
--   contributor  去敏导出里的贡献者编号（16 位小写十六进制）
--   received     服务器收到这份导出的那一天（北京时间）
--   data         导出里约定的 11 个字段（JSON）
-- 在云开发环境的 PostgreSQL 里执行一次。用 CloudBase 的 AI 工具时对应
-- managePgDatabase(action="applyMigration")，步骤见 README「部署」。

CREATE TABLE public.tappo_submissions (
  contributor text PRIMARY KEY CHECK (contributor ~ '^[0-9a-f]{16}$'),
  received    date NOT NULL,
  data        jsonb NOT NULL
);

-- 打开行级安全，并且不设任何策略：这个平台默认让匿名用户能读新建的表，这一句把网页 / 小程序端
-- （anon、authenticated）挡在外面，只有带密钥的服务端（service_role）能读写。密钥只放在云函数的环境变量里。
ALTER TABLE public.tappo_submissions ENABLE ROW LEVEL SECURITY;

-- 再把平台默认发给这两个客户端角色的权限直接收掉：就算以后有人误加了策略，外面也碰不到这张表
REVOKE ALL ON TABLE public.tappo_submissions FROM anon, authenticated;


-- 原子条件写（服务端 POST 用，index.js 的 pgStore.putIfNewer 调用）。
-- 一条语句完成：INSERT，撞上已有行时 DO UPDATE 只在【不更旧】的条件下执行，
-- WHERE 子句挡掉旧份（返回空集 → stored=false）。比较口径和 rules.js 的
-- isNewerOrEqual 一致：导出日期更晚算新；同一天里箱数相同也算不旧（允许改
-- UID 记号）、箱数更多才算新。
-- 不用「SELECT FOR UPDATE 再写」的写法：READ COMMITTED 下 FOR UPDATE 锁不住
-- 尚不存在的行（无间隙锁），同一新贡献者的两份并发首次提交会都查到空、后写的
-- 无条件覆盖先写的。单条 ON CONFLICT ... WHERE 则在冲突时锁住最新已提交元组、
-- 重算 WHERE——首次并发与既有行并发都原子。
-- 已部署过的库迁移：本函数是 CREATE OR REPLACE，重跑这句 schema 即完成升级，
-- 不动表结构、不迁移数据。
CREATE OR REPLACE FUNCTION public.tappo_upsert_latest(
  p_contributor text,
  p_received   date,
  p_data       jsonb
) RETURNS boolean LANGUAGE sql AS $$
  WITH upserted AS (
    INSERT INTO public.tappo_submissions (contributor, received, data)
    VALUES (p_contributor, p_received, p_data)
    ON CONFLICT (contributor) DO UPDATE
      SET received = EXCLUDED.received,
          data     = EXCLUDED.data
      WHERE (EXCLUDED.data ->> 'generated') > (public.tappo_submissions.data ->> 'generated')
         OR (
           (EXCLUDED.data ->> 'generated') = (public.tappo_submissions.data ->> 'generated')
           AND (EXCLUDED.data ->> 'recorded')::int >= (public.tappo_submissions.data ->> 'recorded')::int
         )
    RETURNING 1
  )
  SELECT EXISTS(SELECT 1 FROM upserted);
$$;
