// Synthetic test contract. Map test IDs, fixtures and endpoints to the isolated application.
import {test, expect} from '@playwright/test';
for (const shipped of [false,true]) {
 test(shipped?'AC03 shipped':'AC01 AC02 AC04 partial cancel',async ({page,request})=>{
    const seed=await request.post('/test-fixtures/bundles',{data:{shipped}});
    expect(seed.ok()).toBeTruthy();
    const {id,siblingState,flowCount}=await seed.json();
    await page.goto('/orders/'+encodeURIComponent(id));
    const btn=page.getByTestId('cancel-item');
    if(shipped) await expect(btn).toBeDisabled();
    else {
        const response=page.waitForResponse(r=>r.url().endsWith('/cancel-item')&&r.request().method()==='POST');
        await btn.click();const first=await response;
        expect(first.ok()).toBeTruthy();
        const key=first.request().headers()['idempotency-key'];expect(key).toBeTruthy();
        const repeat=await request.post('/orders/'+encodeURIComponent(id)+'/cancel-item',
         {headers:{'Idempotency-Key':key},data:first.request().postDataJSON()});
        expect(repeat.ok()).toBeTruthy();
        await expect(page.getByTestId('item-state')).toHaveText('已撤销');
    }
    await expect.poll(async()=>{
      const res=await request.get('/test-fixtures/bundles/'+encodeURIComponent(id)+'/audit');
      expect(res.ok()).toBeTruthy();return res.json();
    },{timeout:30000}).toMatchObject({drained:true,siblingState,flowCount,
       itemState:shipped?'SHIPPED':'CANCELLED',cancelEvents:shipped?0:1});
 });
}
