# How Our Product Matcher Works (Explained to a 5-Year-Old)

> **Live App:** https://product-matcher-1u3k.onrender.com/  
> **Source Code:** https://github.com/lazywolf01/product-matcher

Imagine you found a toy you love in one big store (**Amazon**), and you want to ask a little helper robot:
**"Do two other stores sell this *exact same toy*, and can I buy it right now?"**

Here is how our helper robot figures it out, step by step:

---

### Step 1: Read the Toy's Nametag
First, you give the robot an Amazon link.  
The robot reads the box carefully (ignoring pop-ups like *"Add to your order"*) and writes down:

1. **Who made it** (the **Brand**, like *Apple*, *Samsung*, *Nike*, or *VW*).
   - *Smart trick:* Sometimes two stores use different nicknames for the same maker—like **"Visio World"** on Amazon and **"VW"** on Flipkart, or **"U.S. Polo Assn."** and **"USPA"**. Our robot knows those nicknames mean the same maker!
2. **Its exact name & secret code** (the **Model** and **Model Code**, like `iPhone 17 Pro` / `MG8N4HN/A` or `VW43AQ3`).
3. **The special rule sticker** for that kind of toy:
   - **Smartphones:** How much memory & storage it has (like `8 GB / 128 GB`, or `512 GB` for iPhones).
   - **TVs:** How wide the screen is (like `43 inches` or `55 inches`—and if another store writes it in centimeters like `109 cm` or `139 cm`, the robot converts it automatically!).
   - **Sneakers & T-shirts / Polos / Jerseys:** What **colour** it is (like *Black* or *Navy Blue*).

---

### Step 2: Walk Into the Right Two Stores
Our robot knows which stores sell which toys, so it doesn't waste time looking in the wrong place:

- **Smartphones** or **TVs** → Check **Flipkart** and **Croma**.
- **Sneakers** or **T-shirts / Polos / Jerseys** → Check **Flipkart** and **Myntra**.

---

### Step 3: Find the Shelf (Two Ways!)
At each store, the robot looks for the product page in two ways:
1. First, it checks a giant map (**Google Search**) for the exact brand, model, size/colour, or secret model code.
2. If the map misses the right size or colour, the robot walks straight to the **store's own search bar** (`flipkart.com/search`, `croma.com/searchB`, etc.) and checks the top shelves directly!

---

### Step 4: Pick the Exact Twin — Never a Lookalike!
Just looking similar isn't good enough. Our robot uses **two judges**—strict rules first, then a smart AI helper—to check every candidate:

1. **No fake accessories!** If you showed the robot an *iPhone*, a **phone case** or **screen guard** that happens to have `"iPhone 15"` or its model code written on it gets thrown out immediately.
2. **Exact size & colour only!**
   - Asked for a **512 GB** phone and the store only has **256 GB**? Nope—not a match!
   - Asked for a **43-inch** TV and the store only has **55-inch**? Nope!
   - Asked for **Black** sneakers and the store only has **White**? Nope! (For shoes and shirts, our AI helper can even peek at the **pictures** to make sure the colours truly match.)
3. **Check the back of the box too!** Even if a store shortens the title on the shelf, the robot reads deep inside the **Specifications** list to verify the secret model code (like `VW43AQ3`).

---

### Step 5: Peek at the Price & Shelf Tag
Once the robot finds the **exact twin**, it checks whether you can put it in your basket right now—ignoring neighboring boxes (like a sold-out `1 TB` option sitting next to an in-stock `512 GB` phone!):

- **● In stock:** Found the exact twin, and there is a live **"Buy Now"** or **"Add to Cart"** button! We show you the link and price.
- **● Out of stock:** Found the exact twin, but it says **"Sold Out"**, **"Currently Unavailable"**, or **"Notify Me"**. We still show you the link so you know the store carries it.
- **○ Not listed:** We checked the store and couldn't find that exact product/variant at all.
