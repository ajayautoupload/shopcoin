(() => {
  const dictionary = {
    first_name: ['पहला नाम लिखें', 'Enter first name'], last_name: ['अंतिम नाम लिखें', 'Enter last name'],
    phone: ['मोबाइल नंबर लिखें', 'Enter mobile number'], mobile: ['मोबाइल नंबर लिखें', 'Enter mobile number'], mobile_number: ['मोबाइल नंबर लिखें', 'Enter mobile number'],
    email: ['ईमेल पता लिखें', 'Enter email address'], username: ['यूज़रनेम दर्ज करें', 'Enter username'], password: ['पासवर्ड लिखें', 'Enter password'], password1: ['पासवर्ड लिखें', 'Enter password'], password2: ['पासवर्ड दोबारा लिखें', 'Confirm password'], old_password: ['मौजूदा पासवर्ड लिखें', 'Enter current password'], new_password1: ['नया पासवर्ड लिखें', 'Enter new password'], new_password2: ['नया पासवर्ड दोबारा लिखें', 'Confirm new password'],
    confirm_password: ['पासवर्ड दोबारा लिखें', 'Confirm password'], business_name: ['व्यवसाय का नाम लिखें', 'Enter business name'], shop_name: ['दुकान का नाम लिखें', 'Enter shop name'],
    address: ['पूरा पता लिखें', 'Enter full address'], shop_address: ['दुकान का पता लिखें', 'Enter shop address'], city: ['शहर लिखें', 'Enter city'], state: ['राज्य लिखें', 'Enter state'], pincode: ['पिन कोड लिखें', 'Enter PIN code'], shop_pincode: ['पिन कोड लिखें', 'Enter PIN code'],
    price: ['कीमत दर्ज करें', 'Enter price'], unit_price: ['प्रति इकाई कीमत दर्ज करें', 'Enter unit price'], discount_price: ['छूट वाली कीमत दर्ज करें', 'Enter discounted price'], discount: ['छूट दर्ज करें', 'Enter discount'], quantity: ['मात्रा दर्ज करें', 'Enter quantity'], qty: ['मात्रा दर्ज करें', 'Enter quantity'], stock: ['स्टॉक मात्रा दर्ज करें', 'Enter stock quantity'],
    description: ['विवरण लिखें', 'Enter a description'], shop_description: ['दुकान का परिचय लिखें', 'Describe your shop'], title: ['शीर्षक लिखें', 'Enter a title'], offer_text: ['ऑफर का विवरण लिखें', 'Describe the offer'], cta_text: ['बटन का टेक्स्ट लिखें', 'Enter button text'], cta_url: ['वैकल्पिक लिंक दर्ज करें', 'Enter optional link'],
    due_date: ['देय तारीख चुनें', 'Select due date'], reference: ['संदर्भ दर्ज करें', 'Enter reference'], reason: ['कारण लिखें', 'Enter a reason'], notes: ['नोट लिखें', 'Add notes'], message: ['संदेश लिखें', 'Write a message'], body: ['संदेश लिखें', 'Write a message'], q: ['नाम या मोबाइल नंबर खोजें', 'Search name or mobile number'], search: ['खोजें', 'Search'], query: ['खोजें', 'Search'],
    amount: ['राशि दर्ज करें', 'Enter amount'], paid_amount: ['प्राप्त राशि दर्ज करें', 'Enter amount received'], payment_amount: ['भुगतान राशि दर्ज करें', 'Enter payment amount'], payment_received: ['प्राप्त भुगतान दर्ज करें', 'Enter payment received'], discount_mode: ['छूट का प्रकार चुनें', 'Choose discount type'], redemption_coins: ['रिडीम करने वाले कॉइन दर्ज करें', 'Enter coins to redeem'], coins: ['कॉइन की संख्या दर्ज करें', 'Enter coin amount'], category: ['श्रेणी लिखें', 'Enter category'], sizes: ['साइज़ कॉमा से अलग करके लिखें', 'Enter sizes, separated by commas'], colors: ['रंग कॉमा से अलग करके लिखें', 'Enter colors, separated by commas'],
  };
  const labelHint = (el) => {
    const label = el.labels && el.labels.length ? el.labels[0].textContent.toLowerCase() : '';
    const id = `${el.name || ''} ${el.id || ''}`.toLowerCase().replaceAll('_', ' ');
    if (id.includes('name') && label.includes('customer')) return ['ग्राहक का नाम लिखें', 'Enter customer name'];
    if (id.includes('name') && label.includes('product')) return ['प्रोडक्ट का नाम लिखें', 'Enter product name'];
    if (id.includes('name') && (label.includes('shop') || label.includes('store'))) return ['दुकान का नाम लिखें', 'Enter shop name'];
    if (id.includes('name') && label.includes('owner')) return ['मालिक का नाम लिखें', 'Enter owner name'];
    if (id.includes('name')) return ['नाम लिखें', 'Enter name'];
    return null;
  };
  const apply = (root = document) => {
    const hindi = document.documentElement.lang.toLowerCase().startsWith('hi');
    root.querySelectorAll('input:not([type="hidden"]):not([type="submit"]):not([type="button"]):not([type="reset"]):not([type="checkbox"]):not([type="radio"]):not([type="file"]), textarea').forEach((el) => {
      const key = (el.name || el.id || '').split('-').pop().toLowerCase();
      const entry = labelHint(el) || dictionary[key];
      if (!entry) return;
      if (el.type === 'number') {
        el.placeholder = /quantity|qty|stock|coins|redemption_coins/.test(key) ? '1' : '0.00';
      } else if (el.type === 'date') {
        return;
      } else {
        el.placeholder = entry[hindi ? 0 : 1];
      }
      el.dataset.shopcoinPlaceholder = '1';
    });
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => apply()); else apply();
  window.addEventListener('shopcoin-language-change', () => apply());
  new MutationObserver((records) => records.forEach((record) => record.addedNodes.forEach((node) => { if (node.nodeType === 1) { if (node.matches('input,textarea')) apply(node.parentElement || document); else apply(node); } }))).observe(document.documentElement, { childList: true, subtree: true });
})();
