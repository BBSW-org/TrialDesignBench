alpha  <- 0.025  # overall one-sided type I error rate
alpha1 <- 0.001  # nominal one-sided level at the interim analysis
t1     <- 0.75   # information fraction at the interim analysis
cat("Inputs: alpha =", alpha, "; alpha1 =", alpha1, "; information fraction =", t1, "\n")

# The final nominal level is tabulated in the SAP (Section 9.3, Table 4).
final_alpha <- 0.02496
cat("Method: value taken from SAP Table 4, no calculation\n")
cat(sprintf("Final nominal one-sided level = %.5f\n", final_alpha))
