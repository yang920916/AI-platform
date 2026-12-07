/* 與伺服器溝通：所有請求走同一個入口，統一處理登入逾時與錯誤訊息。 */
class ApiError extends Error{constructor(message,status,data){super(message);this.status=status;this.data=data}}

async function apiRequest(method,url,body){
  let res;
  try{
    res=await fetch(url,{method,credentials:'same-origin',headers:body===undefined?{}:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});
  }catch(_){
    throw new ApiError('無法連線到伺服器，請確認網路後再試',0);
  }
  if(res.status===401){location.href='/login';throw new ApiError('登入已逾時，請重新登入',401)}
  let data=null;
  try{data=await res.json()}catch(_){}
  if(!res.ok){
    const detail=data&&data.detail;
    const message=typeof detail==='string'?detail:Array.isArray(detail)?'送出的資料格式不正確':`發生錯誤（${res.status}）`;
    throw new ApiError(message,res.status,data);
  }
  return data;
}

const apiGet=url=>apiRequest('GET',url);
const apiPost=(url,body)=>apiRequest('POST',url,body);
const apiPut=(url,body)=>apiRequest('PUT',url,body);
