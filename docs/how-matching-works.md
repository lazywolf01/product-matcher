# How Our Product Matcher Works (Explained to a 5-Year-Old)

Imagine you have a favorite toy from one big toy store (**Amazon**), and you want to see if **two other toy stores** sell the *exact same toy*—and whether you can buy it right now!

Here is what our little helper robot does, step by step:

---

### Step 1: Read the Toy's Nametag
First, you hand the robot an Amazon link.
The robot looks closely at the toy's nametag and writes down:
1. **Who made it** (the *Brand*, like Apple, Samsung, or Nike).
2. **What its exact name is** (the *Model*, like "iPhone 15" or "Air Force 1").
3. **The special rule sticker** for that kind of toy:
   - **Smartphones:** How much memory and space it has (like `8 GB` and `128 GB`).
   - **TVs:** How wide the screen is (like `55 inches`—and if another store writes it in centimeters like `139 cm`, our robot knows the magic trick to convert it!).
   - **Sneakers & T-shirts / Polos / Jerseys:** What **colour** it is (like *Black* or *Navy Blue*).

---

### Step 2: Walk Into the Right Two Stores
Our robot knows which stores carry which things, so it doesn't waste time looking in the wrong aisle:
- Looking for a **Smartphone** or a **TV**? → Walk to **Flipkart** and **Croma**.
- Looking for **Sneakers** or a **T-shirt / Polo / Jersey**? → Walk to **Flipkart** and **Myntra**.

---

### Step 3: Look for Twins — Not Lookalikes!
On each store's shelves, the robot picks up the best-looking matches and checks them carefully.

It uses **strict rules** so it doesn't get fooled by lookalikes:
- If you asked for a **128 GB** phone and the other store only has a **256 GB** phone, that's a *different* toy! The robot says **"No, not that one."**
- If you asked for a **55-inch** TV and the store only has a **43-inch** TV, nope!
- If you asked for **Blue** sneakers and the store only has **Red** ones, nope! (For shoes and shirts, the robot even peeks at the **photos** to make sure the colours truly match.)

---

### Step 4: Check the Shelf Tag
Once the robot finds the **exact twin**, it checks if you can actually put it in your shopping basket:

- **In stock:** Found the exact twin, and there is a **"Buy Now / Add to Cart"** button! We hand you the link.
- **Out of stock:** Found the exact twin, but the shelf has a **"Sold Out / Currently Unavailable"** sign. We still show you the link so you know it exists there.
- **Not listed:** We searched the whole aisle and that store doesn't sell your exact toy at all.
