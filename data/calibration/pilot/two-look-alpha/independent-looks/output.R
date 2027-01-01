alpha  <- 0.025  # overall one-sided type I error rate
alpha1 <- 0.001  # nominal one-sided level at the interim analysis
t1     <- 0.75   # information fraction at the interim analysis
cat("Inputs: alpha =", alpha, "; alpha1 =", alpha1, "; information fraction =", t1, "\n")

# No rejection at either look: (1 - alpha1) * (1 - alpha2) = 1 - alpha.
final_alpha <- 1 - (1 - alpha) / (1 - alpha1)
cat("Method: product rule for two independent tests\n")
cat(sprintf("Final nominal one-sided level = %.5f\n", final_alpha))
