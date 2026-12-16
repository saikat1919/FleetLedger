# Customer account demo

1. Run `.\.venv\Scripts\python.exe manage.py migrate` and `.\.venv\Scripts\python.exe manage.py runserver` from the project folder.
2. Open a published company page and select **Create account**. For a standalone registration, open [Customer registration](http://127.0.0.1:8000/customers/register/).
3. Use sample contact details, choose a password and accept the demo service terms and privacy notice.
4. Select **Create account**. New accounts are active immediately. You’ll see a confirmation page and won’t need to check your inbox.
5. Select **Sign in** on the confirmation page and enter your email and password. If you started from a company page, you’ll return there while the page is published and the company is active. Select **My bookings** to open your account.
6. For direct access, open [Customer sign-in](http://127.0.0.1:8000/customers/login/). This opens **My bookings** after sign-in. The page currently shows the empty state for a new customer.
7. From **My bookings**, open **Profile**. Edit your full name or phone number and select **Save changes**. Your sign-in email stays fixed. Reopen the page to check the saved details.
8. Select **Change password** and enter your current password, then enter the new password twice. No email code is needed. Your current browser stays signed in. Other customer sessions require a new sign-in.
9. Select **Sign out**, then sign in again using the new password.

The email address is still required. Registering again with the same email leaves the existing password, contact details and account status unchanged. Registration does not sign anyone in.

Five failed sign-ins for the same email and IP address trigger a temporary limit. Try again after 15 minutes. Forgotten-password recovery is unavailable in this demo.

The local demo uses draft wording for the service terms and privacy notice, version `demo-1`. Customer accounts are separate from staff accounts.

## Disable or reactivate customer sign-in

1. Sign in as a Platform Super Admin in a separate browser. Open [Customer accounts](http://127.0.0.1:8000/admin/customers/customeraccount/).
2. Find the customer by ID or full sign-in email. Use the **State** filter to show active or disabled accounts.
3. Open the account, choose **Disabled** and select **Save**. This blocks sign-in across all companies. Existing customer sessions return to sign-in on their next request. Staff can still manage the customer's bookings.
4. Choose **Active** and save to restore access. The customer must sign in again with the existing password. Old sessions stay invalid.
5. Open **History** to check who changed access and when. The platform account page keeps shipment details, customer phone numbers and company records private.

## Review bookings after company suspension

1. As Platform Super Admin, open **Companies**, clear **Active** for a company and save. Staff lose access. Customers can still read their bookings and see the company's contact details. New requests and booking changes stop for that company.
2. Re-enable **Active** and save. Sign in again as Company Admin. Open the affected bookings from **Fleet overview** or choose **Reactivation review** under **Booking requests**.
3. Check the quotes and reservations that were open when service resumed. The first booking check after reactivation processes expired offers. A still-valid offer can be accepted, but its reservation stays on hold. Issuing a fresh quote replaces the old offer after the usual availability checks.
4. Open each booking. Check the vehicle, crew, reservation and timeline. Resolve pending changes, incidents and availability conflicts. Record missed events with their actual times and private reasons. For a missed dispatch, the actual start must precede reactivation. Verify the handover before recording a delivery.
5. Confirm the checks and select **Complete reactivation review**. The assigned manager can resume trip updates. Cancelled and completed jobs leave the review queue automatically. New requests and unaffected companies continue normally.

## Find a booking

1. In **My bookings**, select **Active** for requests, quotes, confirmed bookings and trips in progress. **History** shows delivered, failed, cancelled and declined bookings across your transport companies.
2. Pick a status or enter part of a booking reference. Select **Search**. You can paste a full reference in lowercase with or without the hyphen. **Reset filters** clears the search within the current list.
3. As a company admin, open **Booking history** from the workspace. Choose **All bookings** to include ongoing work. Combine a reference, status, request date and vehicle to narrow the results.
4. The request date uses the company's time zone. A vehicle search also finds bookings where that vehicle was replaced or later archived.

## Check customer notifications

1. Open **My bookings**. The number beside **Notifications** counts unread updates across your bookings. The dashboard previews the latest unread notices.
2. Keep the customer page visible. In a separate staff browser, send a quote or post a trip update. The customer page checks every 15 seconds. The demo also checks for expired quotes when it loads the booking list, booking details or inbox.
3. Open **Notifications** and choose **Unread**. Each notice shows the transport company, booking reference, update and local reporting time. Follow the booking link to see its full timeline.
4. Select **Mark as read** for one notice or **Mark all as read** across pages. New arrivals after the displayed list was loaded stay unread. Read notices remain in **All notifications** and on the booking timeline.

These are in-app notices only. Existing timeline entries start unread when the feature is first installed.

## Request a vehicle

1. Open a published company page and select **Request a vehicle**. Sign in or create an account if prompted. Signing in from this link continues to the request form.
2. Enter both addresses and areas. Choose a future pickup window in the time zone shown. For example, select tomorrow from 9 AM to 10 AM.
3. Enter the goods, number of packages and total weight in kilograms. Choose a listed vehicle type or **Help me choose**.
4. Check the pickup contact and enter the delivery contact. Editing either contact here only affects this shipment.
5. Select **Review request**. Use **Edit details** for corrections. Accept the service terms and select **Submit request**.
6. Keep the reference starting with `FL-`. Open **My bookings** and search for it to view the receipt and timeline.

**Requested** means the company has received the request for review. Pricing and a vehicle reservation come later. Retrying the same submission returns its original receipt. Opening a fresh request form starts a separate shipment.

## Review requests as a company admin

1. Sign in to the staff workspace as the admin of the company that received the shipment request. For a side-by-side demo, keep the customer account open in a separate browser or private window.
2. Open **Administration → Booking requests**. Open requests appear oldest first. Filter by review stage or search for the customer’s booking reference.
3. Select **View request** to check addresses, contacts, cargo, handling instructions and the requested pickup window.
4. Add a private note. Refresh the customer’s receipt to check that the note stays private.
5. For a suitable shipment, select **Mark ready for quote**. Find it under **Ready for quote**. The customer still sees **Requested**. This step does not send a price or reserve a vehicle.
6. For an unsuitable shipment, open **Decline request**, enter the reason and select **Decline and share reason**. The request moves to **Declined** and becomes read-only. Refresh the customer’s receipt to see the reason in the timeline.

## Update shipment contacts and access instructions

1. As company admin, open an active booking. Expand **Update contacts and access instructions** below the shipment summary.
2. Update the pickup or delivery name, phone or access instructions as requested by the customer. Clear an instruction to remove it. Record how the customer requested the change and select **Save shipment details**.
3. Open **Shipment contact history** to compare the original request with each revision. Only company admins see the request notes and revision history.
4. In the customer browser, follow the notification to the booking. Once a manager has the job, check **Assigned bookings** and expand **Shipment details**. Both views show the current contacts and instructions.
5. The route, cargo, schedule, quote and customer profile stay unchanged. Closed bookings keep their last contact details and cannot be edited.

## Send and review a quote

1. In **Vehicle register**, check that an active vehicle has both a current driver and a manager with an active staff account.
2. In **Booking requests**, open a request marked **Ready for quote** and select **Prepare quote**. Choose the vehicle and its assigned crew. Enter the offered capacity with units.
3. Use the time zone shown on the form. For example, offer pickup tomorrow from 9 AM to 10 AM and delivery from 1 PM to 2 PM. Choose an expiry before pickup, such as tomorrow at 8 AM. Approved driver leave during the trip or turnaround prevents sending.
4. Enter a positive total in the company currency, the included service and payment terms. Select **Send quote**.
5. In the customer browser, refresh **My bookings** and select **Review quote**. Compare the requested and proposed times. The customer sees the vehicle type and capacity. The driver, manager, vehicle ID and turnaround time stay private.
6. In the admin browser, select **Revise quote**. Select the crew again, check the price and enter a new expiry. Sending the revision keeps the previous offer in the history as **Superseded**.
7. To try a customer decline, open **Decline this quote** and select **Confirm decline**. The shipment stays open and returns to **Awaiting review**. To test expiry separately, issue a short-lived quote and refresh after the deadline. An expired offer returns to **Ready for quote**.

The local demo checks expiry when someone opens a booking list or detail page or acts on a quote. No background worker is required.

## Review comparable bookings

1. As Company Admin, select **Review comparable bookings** while preparing, revising or rescheduling a quote. The comparison opens in a new tab so the original form keeps your edits.
2. Check pickup and delivery areas, company currency and requested cargo. Confirm the offered vehicle type if the customer chose **Help me choose**. Enter any missing area or weight before comparing.
3. Select **Compare bookings**. The initial search covers today and the previous 179 days in the company time zone. It includes loads within 25% of the requested weight. To narrow or broaden the search, adjust the dates or weight boundaries and select **Refresh comparison**.
4. Results use the accepted quote attached to the actual handover. The company, route direction, offered vehicle type and currency must match. With fewer than three matches, **Insufficient comparable bookings** shows the count and hides historical charges.
5. With at least three matches, check the lowest, median and highest accepted charges. The median averages the middle two charges for even sample sizes. Compare weights and package counts. Open the linked booking to review service and payment terms. Return to the original tab to set your own price and send the quote.
6. For optional highlights, a platform admin can enable **Allow Groq quote comparisons** on the company. Then enable **Groq highlights** in **Quote comparison settings**. The local comparison works with both switches off.
7. Select **Highlight a difference with Groq** when comparable loads differ. Groq receives numbered weight and package differences for up to ten of the closest differing loads. FleetLedger displays the chosen example with the original booking link. Use **Report inaccurate highlight** to flag it. A changed request or changed history requires a fresh review.

The local demo limits Groq comparisons to 20 attempts per company per UTC hour per server process. Quote preparation stays available if the provider is unavailable or the history is too small.

## Accept a quote and check the schedule

1. Open **My bookings** in the customer browser and select **Review quote**. Check the price, pickup window, delivery estimate, service and payment terms. Select **Accept and book** on the current offer.
2. Check that the receipt shows **Confirmed** and the accepted pickup window. The original request and quote history remain visible.
3. In the company admin browser, open **Administration → Booking schedule**. The vehicle and driver are reserved from the start of the agreed pickup window through the end of the delivery estimate, plus any turnaround time.
4. To try a scheduling conflict, issue two quotes for overlapping times on the same vehicle before accepting either. Accept the first, then try the second. The first booking stays confirmed. The second returns to **Awaiting review** with an explanation for the customer.
5. On **Booking schedule**, select either a vehicle or a driver, set the times, enter a reason and select **Add block**. A block prevents conflicting quotes and acceptances. If a confirmed booking already overlaps, the schedule shows **Needs attention** and retains the reservation. Select **Remove block** when the resource is available again.

## Withdraw, cancel or reschedule

Use separate bookings for the withdrawal and cancellation demos. Both actions close the booking when completed.

1. Open a **Requested** or **Quoted** shipment in **My bookings**. Choose **Withdraw request** and confirm. The booking becomes **Cancelled** and any open quote closes.
2. For a **Confirmed** shipment, choose **Request cancellation** and give a reason. The booking stays confirmed and the schedule keeps the slot reserved.
3. In **Booking requests**, open **Pending changes**. Approve the cancellation to release the reservation, or decline it with a reason the customer can read in the timeline. The admin can also cancel a confirmed booking directly by giving a reason. No cancellation fee applies.
4. For a different confirmed shipment, choose **Request a different pickup time** in the customer browser. Enter a new pickup window using the company time zone.
5. In the admin browser, open the pending request. Decline it with a reason or select **Propose a change**. Check the pickup and delivery windows, crew, price and terms. Enter an expiry and send the proposal. An admin can also propose a change directly from a confirmed booking.
6. In **My bookings**, open the shipment and compare the new offer with the confirmed one. Select **Accept proposed change** to replace the original reservation after availability is checked again. Declining, expiry or a conflict leaves the original reservation and agreed price in place.
7. If cancellation is also pending, resolve it before accepting a change. The admin schedule shows which bookings are waiting for a decision.

## Replace a vehicle or driver

1. In **Vehicle register**, prepare another active vehicle of the agreed type with a current driver and manager. To change only the driver, update the original vehicle’s driver assignment first. The existing reservation stays in place until you save its replacement.
2. Open **Booking schedule** while the booking is confirmed and its pickup window is still open or upcoming. Select **Replace vehicle or driver**.
3. Choose the new assignment. Enter its verified usable capacity in kilograms and an internal reason. FleetLedger checks the shipment weight and recognizes simple quoted weights such as `2 tonnes` or `1,500 kg`. The admin verifies other limits such as volume, dimensions and handling requirements.
4. Confirm the agreed service can be provided and select **Replace assignment**. Check **Assignment history** for the original and current reservations. The customer keeps the accepted price, terms and times. Use **Propose a change** if the agreed service needs to change.
5. Sign in as the manager responsible for the replacement vehicle. **Assigned bookings** shows the trip and shipment contacts. A manager who no longer has the vehicle assignment loses access on the next request. Customer prices and internal replacement reasons stay private.

## Review daily dispatch

1. As Company Admin, open **Booking requests**. As a manager, open **Assigned bookings**. The **Dispatch summary** card shows issue counts in the company's time zone. A booking can have several issues but counts once in each category.
2. Select **View dispatch details**. Follow a booking reference to check the underlying job. Admins can filter by vehicle or current manager. Unassigned quote requests appear only in the unfiltered admin view.
3. Select **Generate summary** for suggested actions on up to three priority jobs. The demo works offline with rule-based suggestions. **Refresh** reloads current records and permissions. No action dispatches a vehicle or contacts a customer.
4. In **Dispatch settings**, Company Admins can change the progress reporting interval. The default is 60 minutes. The summary checks current trips, overdue reservations, today's pickups, conflicts and pending admin decisions.

### Optional Groq AI

Dispatch suggestions use `openai/gpt-oss-20b` through Groq. Install the packages in `requirements.txt`. On a fresh checkout, copy `.env.example` to `.env` beside `manage.py` and set a private `DJANGO_SECRET_KEY`. Keep the same Django secret across restarts. Git ignores `.env`.

1. Paste the key from [Groq Console](https://console.groq.com/keys) after `GROQ_API_KEY=` in `.env` and restart Django. Existing system environment variables take precedence.
2. In Platform Administration, edit the company, select **Allow Groq dispatch summaries** and save. In **Dispatch settings**, the Company Admin can enable **Use Groq for dispatch suggestions**. Either switch can pause AI.
3. Select **Generate summary**. When jobs need attention, Groq chooses a priority for each highlighted job. It receives temporary job numbers, statuses, issue labels and timing flags. FleetLedger supplies the actual references, times and suggested actions. Refreshing the page with **Refresh** does not send data to Groq.
4. Select **Flag inaccurate suggestion** to record feedback. Company Admins can check **Activity history**. The platform company page shows aggregate counts.

The local demo allows each company 20 requests per feature per UTC hour per server process, with a 10-second connection timeout. The limits are in `fleetledger/settings.py`. Failed or unsupported results fall back to rules. The app rechecks access and current records before showing results.

## Explain a profit change

1. Sign in as Company Admin. Open **Vehicle profit and loss** or **Company profit and loss** and select **Explain change**. Select one vehicle or **Whole company**.
2. Choose a week, month, the latest two finalized months or four custom dates. Weeks begin on Monday. Current weeks and months compare the same number of completed local days. Choose custom dates to include today. **Supported questions** shows the accepted wording for typed comparisons.
3. Select **Compare periods**. Check the dates, basis and any missing income or pending deliveries. The missing count covers currently active vehicles on each date and recorded days for archived vehicles. Vehicle profit always excludes payroll. Company net profit includes payroll once for each of two complete finalized months. Other comparisons use the same before-payroll basis on both sides.
4. Read the **Effect on profit** column. For example, BDT 4,000 less income, BDT 1,500 more fuel and BDT 500 more road costs reduce profit by BDT 6,000. Check **Dated fuel entries** or **Transactions** for the original records. Currencies are compared separately.
5. For optional highlights, enable **Allow Groq profit explanations** on the company in Platform Administration. Then as Company Admin open **Profit AI settings** under **Explain change**, enable **Enable Groq highlights** and save. These switches are independent of dispatch.
6. Compare periods with at least two changed components in one currency. Select **Highlight key changes with Groq**. Groq receives ranked component labels and directions grouped by temporary numbers. It selects a second factor to explain alongside the largest change. Django supplies the wording and values locally. Use **Report inaccurate highlights** to flag a result.

## Scan a vehicle expense receipt

1. Install the packages in `requirements.txt` and run `python manage.py migrate`. Receipt scans use `qwen/qwen3.8-27b` through Groq with the same API key as dispatch.
2. In Platform Administration, edit the company and select **Allow receipt scanning**. As Company Admin, open **Vehicle expenses**, expand **Receipt settings** and enable scanning. Both switches default to off.
3. As an authorized manager or Company Admin, choose the operating day and **Add expense** for an eligible vehicle. Expand **Scan receipt**. Choose a JPEG or PNG up to 5 MB and 24 megapixels. Use the preview sliders to trim payment details and private information. Changing the file replaces the preview.
4. Select **Scan receipt** to send the cropped image directly to Groq. FleetLedger removes metadata and converts the photo to JPEG. All visible details go to the provider. Compare the proposed fields with the photo. Check unclear dates, missing fields and competing totals. If the currency is unclear or different, enter the amount manually in the company currency. Use **Continue without receipt** to detach the image.
5. Enter the operating-day cost for fuel. For example, a BDT 1,200.50 refill may represent BDT 750 of fuel used that day. Enter 750 if that is the verified daily cost. Check the operating day, vehicle, type, category and amount. Confirm and select **Save expense**. Only the saved expense affects reports.
6. Open drafts from **Vehicle expenses** on the original operating date. Uploading the same image reopens the accessible draft or linked expense. A possible duplicate from another photo needs Company Admin review and a recorded reason. Use **Report inaccurate scan** for feedback.
7. Select **View receipt** on the saved expense. Corrections and removals retain the original evidence and the change history.

For this local demo, the SQLite database holds the cropped, metadata-stripped receipt image, source fields and review record. Keep database backups private. Draft access expires after seven days. The next expense list visit or scan clears expired drafts for that company. Linked evidence stays with the expense. Confirm retention and processing rules before enabling this for real company data.

The default company limit is 20 new scans per UTC hour per server process. Vision requests use a 20-second timeout. If Groq is unavailable or the photo is unreadable, the form keeps existing expense inputs for manual entry.

## Draft a customer update

1. In Platform Administration, edit the company and enable **Allow Groq customer update drafts**. As Company Admin, open **Dispatch summary**, expand **Dispatch settings**, enable **Use Groq for customer update drafts** and save. The dispatch suggestion switch is independent.
2. Open a confirmed or active trip as the Company Admin or currently assigned manager. Select **Draft customer update** from **Trip progress** or **Incidents**. Use the regular incident form to log an incident. An incident with a customer explanation already publishes that explanation. Use a draft for a new update or follow-up.
3. Check the current customer-visible status, incident and estimate. Choose the shareable reason and confirmed next step. Choose **Other** to enter your own reason. Verify the estimate in the booking time zone or clear it and select **ETA unavailable**. Before dispatch, the update posts as a delay.
4. Confirm the facts and select **Generate draft**. Groq receives the status, reason category, next step and whether an estimate is available. FleetLedger keeps custom text, dates, staff notes and contact details local. The model selects from approved wording. When Groq is unavailable or the hourly limit is reached, the same fields produce standard wording for review.
5. Review and edit the customer message. The ETA is shown separately. Never include private notes or staff contact information. To change the verified facts, discard the draft and start again. **Report inaccurate draft** flags a suggestion for review.
6. Check the approval box and select **Approve and publish**. This creates one timeline update and one in-app notice. The trip stage stays the same. A newer milestone, incident or ETA requires a new review. The regular progress form remains available.

Drafts expire after one hour. Publishing, discarding or detecting a stale draft clears its editable text. The next visit to the company's drafting screen clears expired text. The approved message remains on the booking event with its author. The local demo allows 20 generation attempts per company per UTC hour per server process.

## Dispatch and track a shipment

1. For a short demo, set the pickup window to begin five minutes from now in the company time zone. Set the quote to expire when pickup starts and accept it before then. Leave the confirmed booking open in the customer browser.
2. In a separate browser, sign in as the assigned manager and open **Assigned bookings**, or as the company admin and open **Booking schedule**. Select **Update trip progress**.
3. Once the reserved period starts, choose **On the way to pickup** and select **Post update**. FleetLedger checks the assignment, leave, blocks, competing trips and pending cancellations. The admin can optionally share a public vehicle ID. The internal registration and crew details stay private.
4. Watch the customer page. **My bookings** and the confirmed or active shipment page check for changes every 15 seconds while visible. Tracking uses staff reports. It does not use GPS.
5. Post **Picked up** when the company receives the goods, then **In transit** when the vehicle leaves. Managers post at the current time. An admin recording an earlier milestone enters the actual time and a private reason.
6. Select **Report a delay**, add a customer-facing reason and enter a revised delivery estimate or select **ETA unavailable**. Use **Update progress or ETA** for a later estimate. The customer timeline keeps earlier reports.
7. Open **Active trips** as the admin to review progress. If the revised estimate plus turnaround overlaps a later reservation for the vehicle or driver, **Booking schedule** flags both jobs. The planned end alone does not release an active trip.

The admin can still cancel with a reason before pickup or replace compatible resources while the pickup window is open. After dispatch, customers contact the company for help. After pickup, cancellation and replacement are closed.

## Confirm delivery and review the receipt

1. Open **Update trip progress** for an **In transit** booking as the assigned manager or company admin. Keep the booking open in the customer browser.
2. In **Confirm delivery**, enter the actual receiver’s name. Leave the handover time blank to use the current time, or enter the actual handover time in the displayed time zone. It must be after the last trip update and no later than now. Add optional remarks that the customer can read.
3. Select **Confirm delivery**. The booking becomes **Delivered**, and the reservation leaves **Booking schedule** and **Assigned bookings**. Submitting twice keeps the first receipt.
4. In **My bookings**, open **View delivery confirmation** to check the staff-recorded handover, receiver, time, remarks and business contact. Delivery leaves payment awaiting confirmation.
5. As the admin, open **Booking requests**, choose **Delivered** and select **Apply**. Open the booking to check who recorded the handover and when. To document a dispute or its resolution, enter a private note under **Delivery dispute or outcome**. Only the optional customer update is shared. The original receipt stays unchanged.

## Correct a trip milestone

1. As company admin, open a booking and find **Customer timeline**. Select **Correct milestone** below a dispatch, pickup, transit, delay, progress, delivery or failed delivery entry.
2. Enter the corrected time in the displayed time zone or leave it blank to keep the current time. Review the customer note. Enter a separate private reason and select **Save correction**.
3. Check the updated timeline and notification in the customer browser. The admin can see the original entry and each correction, including the author and private reason.
4. A corrected time must stay within the original assignment and preserve trip order. Handover must follow the last trip update. Corrections keep the booking status, receiver and reservation history intact.
5. To move a delivery to another date, review both income days. If the fare is linked, first use **Review daily income** to reverse the link. Both days must be eligible and open. Confirm the date change, then reconcile the fare on the corrected day. Blocked accounting changes appear in reconciliation history.

## Report an incident and retry delivery

1. As the assigned manager or company admin, open **Manage incidents** from a confirmed booking or active trip. The admin can find affected bookings with **Booking requests → Open incidents**.
2. Choose the problem and its impact. Record operational details for staff. If service is affected or delayed, include a separate explanation for the customer. A report with no impact on service stays private.
3. For the demo, choose **Recipient unavailable** and **Service delayed** on an in-transit shipment. Share “The recipient was unavailable. We’ll try again this afternoon.” Check **My bookings** in the customer browser. The trip remains **In transit** and shows **ETA unavailable** until staff provide a revised estimate.
4. Use **Trip progress** to post another attempt and a new delivery estimate. When the issue is resolved, select the open incident, enter a private resolution and optionally share an update. The vehicle and driver remain reserved. Use **Confirm delivery** once the goods are handed over.

## Close a failed delivery

1. Use a separate booking for this demo. Before pickup the admin can replace resources or cancel with a reason. After pickup, keep the trip active until the goods have been accounted for.
2. As the company admin, open **Manage incidents** for a **Picked up** or **In transit** booking with an open incident. Expand **Close as delivery failed** and select the incident.
3. Enter the failure time or leave it blank for now. Give the customer a reason. Separately record the verified location and custody of the goods in the staff-only field. Confirm verification and select **Confirm failure and release reservation**.
4. Check **Booking requests → Delivery failed** for the original incident history, verification details and released reservation. The customer sees the failure time, shared reason and business contact. Further transport requires a new booking with customer agreement.

## Try the mock checkout

1. In the customer browser, open **My bookings** and find a **Delivered** shipment. Select **Make a mock payment**. The demo uses the full price and currency from the accepted quote. No payment account or card details are needed.
2. Choose a demo card, mobile wallet or bank transfer. Select **Simulate decline** to show a failed attempt. The booking remains unpaid and you can retry. Cancelling also leaves the payment status unchanged.
3. Select **Confirm mock payment**. Check the receipt for the amount, method, local time and reference beginning with `DEMO-`. Return to **My bookings** to see **Paid (demo)** and reopen the receipt.
4. As company admin, open **Booking requests → Delivered → Manage mock payments**. To correct a payment, enter a private reason and select **Reverse mock payment**. The original receipt stays in the history and shows **Reversed**. The booking returns to **Awaiting payment confirmation**.
5. The customer can use checkout again, or the admin can record a simulated cash, bank transfer or other payment. Both paths share one active payment per booking. No money moves and the demo leaves daily income, commission and payroll unchanged.

## Reconcile a delivered booking with daily income

1. As the company admin, open **Booking revenue** and select the month of handover. An overnight trip belongs to the day the goods were handed over in the booking’s company time zone. The vehicle comes from the reservation used for delivery.
2. Choose **Pending review** and open **Review daily income**. Check the accepted fare, daily total and other linked bookings. The mock payment status is shown for reference.
3. For a fare of 8,000 and other earnings of 4,000, use the option that matches the existing entry.
   - If the driver reported only 4,000, confirm the fare is missing and choose **Add fare and link booking**. The total becomes 12,000. This action can also create the day’s first entry. Replacing **No Income** requires a reason.
   - If the driver reported 12,000 including the fare, confirm it is included and choose **Link without adding**. The total stays 12,000. It must cover all linked fares.
4. Open **Daily vehicle income** to check the links. Reports and commissions use the daily total once. A correction must still cover the linked amount. Reverse links before removing a linked entry.
5. To undo a mistake in an open month, choose the reconciled booking and **Reverse this link**. Check the resulting daily total and enter a reason. Reversing an added fare subtracts it. Reversing an included fare keeps the recorded total. Both return the booking to review and preserve the audit history.
6. Check **Exception** for locked months or mismatched delivery and income details. Payroll preview lists unresolved bookings. Finalizing with outstanding items requires acknowledgement and a reason, which stay with the payroll record. Finalized totals remain locked even if a payment changes or a late delivery is reported.
