/* Only the current operator's public ID. Never navigate, inspect a draft or fetch another page. */
(async () => {
  const creator = location.hostname === "creator.xiaohongshu.com";
  if (!creator && !["www.xiaohongshu.com", "xiaohongshu.com"].includes(location.hostname)) {
    return {logged_in: null, error: "当前页面不是小红书"};
  }
  if (document.querySelector('iframe[src*=captcha],.verify-dialog,[class*=captcha]')) return {risky:true};
  if (/login/i.test(location.pathname) || document.querySelector('.login-container, form[action*="login"], .login-box')) {
    return {logged_in:false};
  }
  const unwrap = value => value?._value ?? value?.value ?? value;
  const firstString = (...values) => values.find(v => typeof v === "string" && v.trim())?.trim() || "";
  const store = document.querySelector("#app")?.__vue_app__?.config?.globalProperties?.$store;
  const roots = [store?.state, window.__NUXT__?.state, window.__INITIAL_STATE__];
  const paths = [
    ["user","userInfo"], ["user","info"], ["userInfo"], ["account","userInfo"],
    ["login","userInfo"], ["user","currentUser"], ["currentUser"], ["Auth","userInfo"],
  ];
  const ids = new Set();
  let operator;
  for (const root of roots) {
    for (const path of paths) {
      let user = unwrap(root);
      for (const key of path) user = unwrap(user?.[key]);
      if (!user || user.guest || user.isGuest) continue;
      const own = unwrap(user.basicInfo) || user;
      const fields = [user.userId, user.user_id, own.userId, own.user_id];
      const id = firstString(...fields);
      if (fields.some(value=>typeof value==='string' && value.trim() && value.trim()!==id)) {
        return {logged_in:null, conflict:true, error:"当前登录账号 ID 有冲突，请先核对官方页"};
      }
      if (!/^[a-zA-Z0-9_-]{1,128}$/.test(id) || id === '0') continue;
      ids.add(id);
      const nickname = firstString(own.nickname, own.nickName, own.nick_name, own.userName);
      if (!operator || (!operator.nickname && nickname)) {
        operator = {logged_in:true, user_id:id, nickname,
          avatar:firstString(own.avatar, own.imageb, own.image, user.avatar), source:"signed-in-state"};
      }
    }
  }
  if (!creator) {
    const link = document.querySelector('.main-container .user a[href*="/user/profile/"], .side-bar .user a[href*="/user/profile/"]');
    const id = link?.getAttribute("href")?.match(/\/user\/profile\/([a-zA-Z0-9_-]+)(?:[/?#]|$)/)?.[1];
    if (id) {
      ids.add(id);
      if (!operator) operator = {logged_in:true, user_id:id, nickname:"", source:"own-navigation"};
    }
  }
  if (ids.size > 1) return {logged_in:null, conflict:true, error:"页面账号信息不一致，请刷新官方页后再核对"};
  return operator || {logged_in:null, error:"未读到当前小红书账号 ID，请在本资料中打开本人主页后重新核对"};
})()
