-- 收掉平台默认发给客户端角色的权限：这张表只给带密钥的服务端（service_role）用。
REVOKE ALL ON TABLE public.tappo_submissions FROM anon, authenticated;
