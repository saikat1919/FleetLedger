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

## Send and review a quote

1. In **Vehicle register**, check that an active vehicle has both a current driver and a manager with an active staff account.
2. In **Booking requests**, open a request marked **Ready for quote** and select **Prepare quote**. Choose the vehicle and its assigned crew. Enter the offered capacity with units.
3. Use the time zone shown on the form. For example, offer pickup tomorrow from 9 AM to 10 AM and delivery from 1 PM to 2 PM. Choose an expiry before pickup, such as tomorrow at 8 AM. Approved driver leave during the trip or turnaround prevents sending.
4. Enter a positive total in the company currency, the included service and payment terms. Select **Send quote**.
5. In the customer browser, refresh **My bookings** and select **Review quote**. Compare the requested and proposed times. The customer sees the vehicle type and capacity. The driver, manager, vehicle ID and turnaround time stay private.
6. In the admin browser, select **Revise quote**. Select the crew again, check the price and enter a new expiry. Sending the revision keeps the previous offer in the history as **Superseded**.
7. To try a customer decline, open **Decline this quote** and select **Confirm decline**. The shipment stays open and returns to **Awaiting review**. To test expiry separately, issue a short-lived quote and refresh after the deadline. An expired offer returns to **Ready for quote**.

The local demo checks expiry when someone opens a booking list or detail page or acts on a quote. No background worker is required. Sending a quote does not reserve resources. Customer acceptance and reservations are a separate step.
