alpha  <- 0.025  # overall one-sided type I error rate
alpha1 <- 0.001  # nominal one-sided level at the interim analysis
t1     <- 0.75   # information fraction at the interim analysis
cat("Inputs: alpha =", alpha, "; alpha1 =", alpha1, "; information fraction =", t1, "\n")

# The final analysis receives the alpha the interim analysis did not spend.
final_alpha <- alpha - alpha1
cat("Method: overall alpha minus the interim level\n")
cat(sprintf("Final nominal one-sided level = %.5f\n", final_alpha))
