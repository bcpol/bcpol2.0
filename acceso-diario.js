(()=>{
 if(window.top!==window||new URLSearchParams(location.search).has('demo'))return;
 const token=sessionStorage.getItem('bcpol_session_v2');
 if(!token)return;
 fetch('https://axgbiqbyserypsbtwnjr.supabase.co/functions/v1/bcpol-web-access',{
  method:'POST',credentials:'omit',cache:'no-store',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({action:'visit',token}),keepalive:true
 }).catch(()=>{});
})();
